"""Portable Everything sessions. The ZIP is data only and is read without extracting any paths."""
import hashlib
import io
import json
import math
import os
import stat
import time
import zipfile
import zlib
from dataclasses import dataclass

from ops_agent import selfcheck
from ops_agent.persistence import atomic_write_bytes
from . import gps_track, reports, walkmap

VERSION = 1
EXTENSION = ".aio-recovery.zip"
MANIFEST = "manifest.json"
SESSION = "session.jsonl"
OBSERVATIONS = "observations.jsonl"
LIMITS = {MANIFEST: 4096, SESSION: 24 * 1024 * 1024, OBSERVATIONS: 4 * 1024 * 1024}
MAX_ARCHIVE = sum(LIMITS.values()) + 64 * 1024
MAX_RECORD = 128 * 1024
MAX_RECORDS = 40000
COVERAGE_KEYS = ("logs", "read_failures", "truncated", "skipped_rows", "capped")


@dataclass(frozen=True)
class Preview:
    records: list
    observations: list
    coverage: dict
    skipped_records: int
    skipped_observations: int
    source_report: dict
    selfcheck_report: dict | None = None

    def describe(self):
        from . import everything
        counts = {kind: sum(row["k"] == kind for row in self.records) for kind in ("sample", "event", "start", "stop")}
        start = next((row for row in self.records if row["k"] == "start"), {})
        note = start.get("bookmark")
        note = everything.clean_note(note.get("note")) if isinstance(note, dict) else ""
        lines = [
            "The bundle checksums match.",
            f"{counts['sample']} readings, {counts['event']} events and {len(self.observations)} map observations.",
            f"Start metadata: {'present' if counts['start'] else 'missing'}. "
            f"End record: {'present' if counts['stop'] else 'missing or interrupted'}.",
            f"Skipped during validation: {self.skipped_records} session records and "
            f"{self.skipped_observations} map observations.",
        ]
        if note:
            lines.append(f"Bookmark note: {note}")
        if self.source_report["skipped"] or self.source_report["truncated"]:
            lines.append(f"The source session had {self.source_report['skipped']} skipped records"
                         + (" and an unread tail." if self.source_report["truncated"] else "."))
        if detail := walkmap.coverage_detail(self.coverage):
            lines.append(detail)
        if self.selfcheck_report is not None:
            lines.append("Source no-radio self-check:\n" + reports.selfcheck_report_text(self.selfcheck_report))
        return "\n\n".join(lines)


def _json(data):
    return json.loads(data, parse_float=_float, parse_constant=_float)


def _float(text):
    value = float(text)
    if not math.isfinite(value) or abs(value) > 1e15:
        raise ValueError("number outside the supported range")
    return value


def _encode(rows):
    return "".join(json.dumps(row, separators=(",", ":"), allow_nan=False) + "\n" for row in rows).encode("utf-8")


def _counts(value, keys):
    if not isinstance(value, dict) or any(type(value.get(k)) is not int or not 0 <= value[k] <= 10**9 for k in keys):
        raise ValueError("Invalid bundle coverage counts.")
    return {k: value[k] for k in keys}


def _source(value):
    counts = _counts(value, ("skipped",))
    if type(value.get("truncated")) is not bool:
        raise ValueError("Invalid bundle source report.")
    return dict(counts, truncated=value["truncated"])


def _coverage(value):
    return _counts(value, COVERAGE_KEYS)


def write(path, records, observations, coverage=None, source_report=None):
    payload = {SESSION: _encode(records), OBSERVATIONS: _encode(observations)}
    check = selfcheck.report_section()["selfcheck"]
    manifest = {
        "format": "aiov2-recovery", "version": VERSION,
        "sha256": {key: hashlib.sha256(raw).hexdigest() for key, raw in payload.items()},
        "coverage": _coverage(dict.fromkeys(COVERAGE_KEYS, 0) if coverage is None else coverage),
        "source": _source({"skipped": 0, "truncated": False} if source_report is None else source_report),
        "selfcheck": {"counts": check["counts"], "summary": check["summary"]},
    }
    payload[MANIFEST] = _encode([manifest])
    for name, raw in payload.items():
        if len(raw) > LIMITS[name]:
            raise ValueError(f"{name} exceeds the bundle size limit.")
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, raw in payload.items():
            archive.writestr(name, raw)
    if output.tell() > MAX_ARCHIVE:
        raise ValueError("The recovery bundle exceeds the archive size limit.")
    atomic_write_bytes(path, output.getvalue(), mode=0o600)


def _read_parts(path):
    try:
        with open(path, "rb", opener=lambda name, flags: os.open(name, flags | os.O_NONBLOCK)) as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_ARCHIVE:
                raise ValueError("The bundle must be a regular file within the size limit.")
            with zipfile.ZipFile(source) as archive:
                entries = archive.infolist()
                if len(entries) != len(LIMITS) or set(archive.namelist()) != LIMITS.keys():
                    raise ValueError("Unexpected, missing or duplicate files in the bundle.")
                parts = {}
                for item in entries:
                    limit = LIMITS[item.filename]
                    if item.file_size > limit or item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                        raise ValueError(f"Unsupported size or compression for {item.filename}.")
                    with archive.open(item) as stream:
                        raw = stream.read(limit + 1)
                    if len(raw) != item.file_size:
                        raise ValueError(f"Unexpected size for {item.filename}.")
                    parts[item.filename] = raw
                return parts
    except (zipfile.BadZipFile, RuntimeError, EOFError, NotImplementedError, zlib.error) as exc:
        raise ValueError("Could not read the recovery archive.") from exc


def _rows(raw, clean, limit):
    rows, skipped = [], 0
    for index, line in enumerate(io.BytesIO(raw)):
        if not line.strip():
            continue
        if index >= limit or len(line) > MAX_RECORD:
            skipped += 1
            continue
        try:
            row = clean(_json(line))
        except (ValueError, RecursionError, OverflowError):
            row = None
        if row is None:
            skipped += 1
        else:
            rows.append(row)
    return rows, skipped


def _session_row(row):
    from . import everything
    row = everything.clean_record(row)
    if row is None or not -2208988800 <= row["ts"] <= 253402300799:
        return None
    if not isinstance(row.get("t"), str):
        return None
    if row["k"] == "start" and "every" in row:
        every = row["every"]
        if type(every) not in (int, float) or not 0 < every <= 86400:
            return None
    if row["k"] == "sample":
        if "gps" in row and not isinstance(row["gps"], dict):
            return None
        if ("lat" in row or "lon" in row) and not walkmap._place(row.get("lat"), row.get("lon")):
            return None
    if row["k"] == "event" and any(not isinstance(row.get(key, ""), str) for key in ("what", "text")):
        return None
    # Guard values used in arithmetic and rendering. Retain all other metadata verbatim.
    if row["k"] == "sample" and any(abs(value) > 1e15 for key in everything.LABELS
                                     if (value := everything.value(row, key)) is not None):
        return None
    return row


def observation(row):
    if not isinstance(row, dict) or not isinstance(row.get("kind"), str) or row["kind"] not in ("wifi", "bt"):
        return None
    if not all(isinstance(row.get(k, ""), str) for k in ("addr", "name", "channel", "auth")) or not row.get("addr"):
        return None
    if not walkmap._place(row.get("lat"), row.get("lon")):
        return None
    if not walkmap._number(row.get("rssi")) or abs(row["rssi"]) > 1e6 or not walkmap._number(row.get("ts")):
        return None
    return row


def inspect(path):
    """Validate the entire archive and return a preview. This function makes no changes to saved sessions."""
    from . import everything
    parts = _read_parts(path)
    try:
        manifest = _json(parts[MANIFEST])
        if (not isinstance(manifest, dict) or manifest.get("format") != "aiov2-recovery"
                or type(manifest.get("version")) is not int or manifest["version"] != VERSION):
            raise ValueError("Unsupported recovery bundle format or version.")
        hashes = manifest.get("sha256")
        if not isinstance(hashes, dict) or set(hashes) != {SESSION, OBSERVATIONS}:
            raise ValueError("Missing or invalid bundle checksums.")
        for name in hashes:
            if hashes[name] != hashlib.sha256(parts[name]).hexdigest():
                raise ValueError(f"Checksum mismatch for {name}.")
        coverage, source = _coverage(manifest.get("coverage")), _source(manifest.get("source"))
        check = manifest.get("selfcheck")
        if "selfcheck" in manifest:
            if not isinstance(check, dict) or not isinstance(check.get("summary"), str):
                raise ValueError("Invalid bundle self-check summary.")
            check = {"counts": _counts(check.get("counts"), ("pass", "fail", "skipped")),
                     "summary": check["summary"]}
    except (RecursionError, UnicodeError) as exc:
        raise ValueError("Invalid recovery manifest.") from exc

    records, skipped = _rows(parts[SESSION], _session_row, MAX_RECORDS)
    session = everything.Session()
    kept = []
    for row in records:
        if (row["k"] == "start" and session.start) or (row["k"] == "stop" and session.stop):
            skipped += 1
            continue
        session.add(row)
        kept.append(row)
    if not kept:
        raise ValueError("The bundle contains no usable session records.")
    session.samples.sort(key=lambda row: row["ts"])
    session.events.sort(key=lambda row: row["ts"])
    rows, dropped = _rows(parts[OBSERVATIONS], observation, walkmap.MAX_HEARD)
    linked = walkmap.in_span(rows, session.t0, session.t1) if walkmap.track_of(session.samples) else []
    observations = walkmap.strongest(linked)
    return Preview(kept, observations, coverage, skipped, dropped + len(rows) - len(observations), source, check)


def unpack_map(row):
    """Read the embedded map from a previously imported local session."""
    rows = row.get("observations")
    if not isinstance(rows, list) or len(rows) > walkmap.MAX_HEARD or any(observation(r) is None for r in rows):
        raise ValueError("Invalid imported map observations.")
    return rows, _coverage(row.get("coverage")), _source(row.get("source"))


def install(preview, directory, now=None):
    """Publish the reviewed records and map together in one new, private, collision-safe session."""
    from . import everything
    source = dict(preview.source_report, skipped=preview.source_report["skipped"] + preview.skipped_records)
    coverage = dict(preview.coverage, skipped_rows=preview.coverage["skipped_rows"] + preview.skipped_observations)
    meta = {"k": "bundle-map", "observations": preview.observations, "coverage": coverage, "source": source}
    contents = _encode([meta, *preview.records])
    os.makedirs(directory, mode=0o700, exist_ok=True)
    if len(contents) > everything.LOAD_MAX_BYTES or not everything.within_budget(
            everything.capture_bytes(directory), len(contents), everything.disk_free(directory),
            everything.CAPTURE_DIR_CAP, everything.FREE_RESERVE):
        raise OSError("The recovery session exceeds the local capture storage budget.")
    stamp = time.strftime("session-%Y%m%d-%H%M%S-recovery", time.localtime(time.time() if now is None else now))
    paths = [os.path.join(directory, stamp + ("" if i == 1 else f"-{i}") + ".jsonl") for i in range(1, 1000)]
    return gps_track.publish_new(paths, contents.decode("utf-8"))
