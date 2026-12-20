"""
Amateur satellites: orbit data, where a satellite is, its passes over the kit and the Doppler shift on its downlink.

Orbit data is two line element sets (TLEs) from Celestrak's amateur group, cached in
~/.cache/ops-agent/amateur.tle and fetched again about once a day (the fetch and its age handling are satlib's).
Positions come from SGP4: the sgp4 package when it can be imported, otherwise the compact near Earth SGP4 below,
which covers every low orbit amateur satellite (orbits under 225 minutes). Deep space orbits need the sgp4 package.
Passes give AOS, LOS, the time and height of the highest point, and the compass bearings. Receive only: nothing
here transmits.

Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
The TLE fetch, checksum, epoch age, compass and countdown helpers are Spectral's, ported in ops_agent/satlib.py,
and are imported from there rather than copied. The SGP4 equations follow the published Spacetrack Report 3 and
Vallado et al. (2006) revision; constants are WGS-72 as SGP4 requires. TLE data is Celestrak's. Satellite
frequencies are facts.

Everything here is pure and needs no screen or radio, so it can be tested on its own.
"""
import calendar
import math
import os
import time

from ops_agent import satlib
from ops_agent.satlib import compass, countdown, tle_checksum, tle_epoch_age  # noqa: F401 (re-exported)

AMATEUR_URL = "https://celestrak.org/NORAD/elements/gp.php?GROUP=amateur&FORMAT=tle"
AMATEUR_FILE = os.path.expanduser("~/.cache/ops-agent/amateur.tle")
TLE_MAX_AGE = 20 * 3600
STALE_DAYS = 14.0          # older orbit data than this drifts by minutes; say so on screen

C_KMS = 299792.458

# NORAD number: (shown name, downlink in Hz, mode). Well known receivable downlinks.
DOWNLINKS = {
    59051: ("Meteor-M2 4", 137900000, "LRPT"),
    57166: ("Meteor-M2 3", 137900000, "LRPT"),
    25544: ("ISS", 145800000, "FM voice and SSTV"),
    27607: ("SO-50", 436795000, "FM"),
    43017: ("AO-91", 145960000, "FM"),
    43678: ("PO-101", 145900000, "FM"),
    44909: ("RS-44", 435640000, "linear (SSB and CW)"),
    7530: ("AO-7", 145975000, "linear and CW beacon"),
}

# WGS-72, as SGP4 is defined against it
_MU = 398600.8
_RE = 6378.135
_XKE = 60.0 / math.sqrt(_RE ** 3 / _MU)
_J2 = 0.001082616
_J3 = -0.00000253881
_J4 = -0.00000165597
_J3OJ2 = _J3 / _J2
_TWOPI = 2.0 * math.pi
_DEG = math.pi / 180.0

# WGS-84 for the observer
_A84 = 6378.137
_F84 = 1.0 / 298.257223563
_OMEGA_E = 7.292115e-5       # rad/s


class SatError(ValueError):
    """Bad orbit data, or a satellite that has decayed or needs deep space SGP4."""


def have_sgp4_package():
    try:
        from sgp4.api import Satrec  # noqa: F401
    except ImportError:
        return False
    return True


# ---- TLEs --------------------------------------------------------------------------------------------------

def _valid_line(line, first):
    return (len(line) >= 69 and line[0] == ("1" if first else "2") and line[1] == " "
            and line[68].isdigit() and int(line[68]) == tle_checksum(line))


def parse_tles(text, check=True):
    """Every satellite in TLE text: a list of (name, line1, line2). Name lines are optional (three or two line
    format); lines with a wrong checksum are skipped when check is set."""
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    out = []
    i = 0
    while i < len(lines) - 1:
        a, b = lines[i], lines[i + 1]
        if a.startswith("1 ") and b.startswith("2 "):
            name = None
            if i > 0 and not lines[i - 1].startswith(("1 ", "2 ")):
                name = lines[i - 1].strip()
                if name.startswith("0 "):
                    name = name[2:].strip()
            if not check or (_valid_line(a, True) and _valid_line(b, False)):
                out.append((name or a[2:7].strip(), a, b))
            i += 2
        else:
            i += 1
    return out


def _exp_field(s):
    """TLE implied decimal fields such as ' 28098-4' -> 0.28098e-4."""
    s = s.strip()
    if not s or s.strip("+-0") == "":
        return 0.0
    sign = -1.0 if s[0] == "-" else 1.0
    s = s.lstrip("+-")
    mant, ex = s[:-2], s[-2:]
    return sign * float("0." + mant) * 10.0 ** int(ex)


def tle_epoch(l1):
    """Unix time of the orbit data's epoch."""
    yy, day = int(l1[18:20]), float(l1[20:32])
    year = 2000 + yy if yy < 57 else 1900 + yy
    return calendar.timegm((year, 1, 1, 0, 0, 0)) + (day - 1.0) * 86400.0


def meteor_orbits(text, now):
    """Accept checksum-correct pairs for our two satellites that SGP4 can propagate."""
    names = {entry[2]: entry[0] for entry in satlib.SATS}
    fresh = {}
    ages, stale = {}, set()
    for _, l1, l2 in parse_tles(text):
        try:
            number = int(l1[2:7])
            if number not in names or number != int(l2[2:7]):
                continue
            days = satlib.tle_epoch_age(l1, now)
            if not math.isfinite(days):
                continue
            if abs(days) > 2:
                stale.add(number)
                continue
            if number in ages and ages[number] <= abs(days):
                continue
            tle = (names[number], l1, l2)
            position, _ = Satellite(*tle, use_package=False).position(now)
            if all(math.isfinite(v) for v in position):
                fresh[number] = tle
                ages[number] = abs(days)
        except (ValueError, ArithmeticError, IndexError):
            continue
    if not fresh:
        return [], "Meteor-M: epoch over 48 h from now" if stale else "Meteor-M: invalid or missing orbits"
    age = math.ceil(max(ages.values()) * 24)
    note = f"Meteor-M: {len(fresh)} of {len(names)} orbits · epoch within {age} h"
    if stale.difference(fresh):
        note += " · other epoch beyond 48 h"
    return list(fresh.values()), note


def meteor_status(now):
    """Use only the local weather cache when opening the tab or scheduling."""
    try:
        with open(satlib.TLE_FILE, "rb") as stream:
            data = stream.read(satlib.MAX_DOWNLOAD + 1)
    except FileNotFoundError:
        return [], "Meteor-M: no saved orbits"
    except OSError:
        return [], "Meteor-M: cannot read saved orbits"
    if len(data) > satlib.MAX_DOWNLOAD:
        return [], "Meteor-M: orbit file too large"
    return meteor_orbits(data.decode("ascii", "replace"), now)


class TleCache:
    """The amateur orbit data on disk with its age. refresh() fetches again when stale (satlib.fetch_tle keeps
    the old file when a fetch fails); sats() parses once per file version."""

    def __init__(self, path=AMATEUR_FILE, url=AMATEUR_URL, max_age=TLE_MAX_AGE, opener=None, clock=time.time):
        self.path, self.url, self.max_age, self.opener, self.clock = path, url, max_age, opener, clock
        self._stamp = None
        self._sats = []

    def refresh(self, timeout=20):
        return satlib.fetch_tle(path=self.path, url=self.url, max_age=self.max_age, timeout=timeout,
                                opener=self.opener)

    def file_age(self):
        """Seconds since the file was written, or None when there is none."""
        try:
            return self.clock() - os.path.getmtime(self.path)
        except OSError:
            return None

    def sats(self):
        try:
            st = os.stat(self.path)
        except OSError:
            return []
        stamp = (st.st_mtime, st.st_size)
        if stamp != self._stamp:
            with open(self.path, encoding="ascii", errors="replace") as f:
                self._sats = parse_tles(f.read())
            self._stamp = stamp
        return list(self._sats)

    def find(self, key):
        """A satellite by NORAD number or name (case blind, substring)."""
        sats = self.sats()
        for s in sats:
            if str(key).isdigit() and int(s[1][2:7]) == int(key):
                return s
        k = str(key).upper()
        for s in sats:
            if k in s[0].upper():
                return s
        return None

    def words(self, now=None):
        age = self.file_age()
        if age is None:
            return "no orbit data yet"
        return "orbit data fetched %.1f h ago" % (age / 3600.0)


# ---- SGP4 --------------------------------------------------------------------------------------------------

class _NearEarth:
    """Compact SGP4 for near Earth orbits (period under 225 minutes). Output is TEME, km and km/s."""

    def __init__(self, l1, l2):
        self.epoch = tle_epoch(l1)
        self.bstar = _exp_field(l1[53:61])
        self.inclo = float(l2[8:16]) * _DEG
        self.nodeo = float(l2[17:25]) * _DEG
        self.ecco = float("0." + l2[26:33].strip())
        self.argpo = float(l2[34:42]) * _DEG
        self.mo = float(l2[43:51]) * _DEG
        no_kozai = float(l2[52:63]) * _TWOPI / 1440.0
        self._init(no_kozai)

    def _init(self, no_kozai):
        x2o3 = 2.0 / 3.0
        ecco, inclo = self.ecco, self.inclo
        eccsq = ecco * ecco
        omeosq = 1.0 - eccsq
        rteosq = math.sqrt(omeosq)
        cosio = math.cos(inclo)
        cosio2 = cosio * cosio
        ak = (_XKE / no_kozai) ** x2o3
        d1 = 0.75 * _J2 * (3.0 * cosio2 - 1.0) / (rteosq * omeosq)
        dl = d1 / (ak * ak)
        adel = ak * (1.0 - dl * dl - dl * (1.0 / 3.0 + 134.0 * dl * dl / 81.0))
        dl = d1 / (adel * adel)
        no = no_kozai / (1.0 + dl)
        if _TWOPI / no >= 225.0:
            raise SatError("deep space orbit: install the sgp4 package")
        ao = (_XKE / no) ** x2o3
        sinio = math.sin(inclo)
        po = ao * omeosq
        con42 = 1.0 - 5.0 * cosio2
        con41 = -con42 - cosio2 - cosio2
        posq = po * po
        rp = ao * (1.0 - ecco)
        if rp < 1.0:
            raise SatError("orbit below the Earth's surface")
        ss = 78.0 / _RE + 1.0
        qzms2t = ((120.0 - 78.0) / _RE) ** 4
        self.isimp = rp < (220.0 / _RE + 1.0)
        sfour, qzms24 = ss, qzms2t
        perige = (rp - 1.0) * _RE
        if perige < 156.0:
            sfour = perige - 78.0
            if perige < 98.0:
                sfour = 20.0
            qzms24 = ((120.0 - sfour) / _RE) ** 4
            sfour = sfour / _RE + 1.0
        pinvsq = 1.0 / posq
        tsi = 1.0 / (ao - sfour)
        eta = ao * ecco * tsi
        etasq = eta * eta
        eeta = ecco * eta
        psisq = abs(1.0 - etasq)
        coef = qzms24 * tsi ** 4
        coef1 = coef / psisq ** 3.5
        cc2 = coef1 * no * (ao * (1.0 + 1.5 * etasq + eeta * (4.0 + etasq))
                            + 0.375 * _J2 * tsi / psisq * con41 * (8.0 + 3.0 * etasq * (8.0 + etasq)))
        cc1 = self.bstar * cc2
        cc3 = -2.0 * coef * tsi * _J3OJ2 * no * sinio / ecco if ecco > 1.0e-4 else 0.0
        x1mth2 = 1.0 - cosio2
        cc4 = 2.0 * no * coef1 * ao * omeosq * (
            eta * (2.0 + 0.5 * etasq) + ecco * (0.5 + 2.0 * etasq)
            - _J2 * tsi / (ao * psisq) * (-3.0 * con41 * (1.0 - 2.0 * eeta + etasq * (1.5 - 0.5 * eeta))
                                         + 0.75 * x1mth2 * (2.0 * etasq - eeta * (1.0 + etasq))
                                         * math.cos(2.0 * self.argpo)))
        cc5 = 2.0 * coef1 * ao * omeosq * (1.0 + 2.75 * (etasq + eeta) + eeta * etasq)
        cosio4 = cosio2 * cosio2
        temp1 = 1.5 * _J2 * pinvsq * no
        temp2 = 0.5 * temp1 * _J2 * pinvsq
        temp3 = -0.46875 * _J4 * pinvsq * pinvsq * no
        self.mdot = (no + 0.5 * temp1 * rteosq * con41
                     + 0.0625 * temp2 * rteosq * (13.0 - 78.0 * cosio2 + 137.0 * cosio4))
        self.argpdot = (-0.5 * temp1 * con42 + 0.0625 * temp2 * (7.0 - 114.0 * cosio2 + 395.0 * cosio4)
                        + temp3 * (3.0 - 36.0 * cosio2 + 49.0 * cosio4))
        xhdot1 = -temp1 * cosio
        self.nodedot = xhdot1 + (0.5 * temp2 * (4.0 - 19.0 * cosio2) + 2.0 * temp3 * (3.0 - 7.0 * cosio2)) * cosio
        self.omgcof = self.bstar * cc3 * math.cos(self.argpo)
        self.xmcof = -x2o3 * coef * self.bstar / eeta if ecco > 1.0e-4 else 0.0
        self.nodecf = 3.5 * omeosq * xhdot1 * cc1
        self.t2cof = 1.5 * cc1
        den = 1.0 + cosio if abs(cosio + 1.0) > 1.5e-12 else 1.5e-12
        self.xlcof = -0.25 * _J3OJ2 * sinio * (3.0 + 5.0 * cosio) / den
        self.aycof = -0.5 * _J3OJ2 * sinio
        self.delmo = (1.0 + eta * math.cos(self.mo)) ** 3
        self.sinmao = math.sin(self.mo)
        self.x7thm1 = 7.0 * cosio2 - 1.0
        self.no, self.cc1, self.cc4, self.cc5, self.eta = no, cc1, cc4, cc5, eta
        self.con41, self.x1mth2 = con41, x1mth2
        self.d2 = self.d3 = self.d4 = self.t3cof = self.t4cof = self.t5cof = 0.0
        if not self.isimp:
            cc1sq = cc1 * cc1
            self.d2 = 4.0 * ao * tsi * cc1sq
            temp = self.d2 * tsi * cc1 / 3.0
            self.d3 = (17.0 * ao + sfour) * temp
            self.d4 = 0.5 * temp * ao * tsi * (221.0 * ao + 31.0 * sfour) * cc1
            self.t3cof = self.d2 + 2.0 * cc1sq
            self.t4cof = 0.25 * (3.0 * self.d3 + cc1 * (12.0 * self.d2 + 10.0 * cc1sq))
            self.t5cof = 0.2 * (3.0 * self.d4 + 12.0 * cc1 * self.d3 + 6.0 * self.d2 * self.d2
                                + 15.0 * cc1sq * (2.0 * self.d2 + cc1sq))

    def propagate(self, tsince):
        """Position and velocity (TEME, km, km/s) tsince minutes after the epoch."""
        t = tsince
        xmdf = self.mo + self.mdot * t
        argpdf = self.argpo + self.argpdot * t
        nodedf = self.nodeo + self.nodedot * t
        argpm, mm = argpdf, xmdf
        t2 = t * t
        nodem = nodedf + self.nodecf * t2
        tempa = 1.0 - self.cc1 * t
        tempe = self.bstar * self.cc4 * t
        templ = self.t2cof * t2
        if not self.isimp:
            delomg = self.omgcof * t
            delm = self.xmcof * ((1.0 + self.eta * math.cos(xmdf)) ** 3 - self.delmo)
            temp = delomg + delm
            mm = xmdf + temp
            argpm = argpdf - temp
            t3 = t2 * t
            t4 = t3 * t
            tempa = tempa - self.d2 * t2 - self.d3 * t3 - self.d4 * t4
            tempe = tempe + self.bstar * self.cc5 * (math.sin(mm) - self.sinmao)
            templ = templ + self.t3cof * t3 + t4 * (self.t4cof + t * self.t5cof)
        am = (_XKE / self.no) ** (2.0 / 3.0) * tempa * tempa
        nm = _XKE / am ** 1.5
        em = self.ecco - tempe
        if em >= 1.0 or em < -0.001 or am < 0.95:
            raise SatError("the orbit has decayed")
        em = max(em, 1.0e-6)
        mm = mm + self.no * templ
        xlm = mm + argpm + nodem
        nodem %= _TWOPI
        argpm %= _TWOPI
        xlm %= _TWOPI
        mm = (xlm - argpm - nodem) % _TWOPI
        sinip, cosip = math.sin(self.inclo), math.cos(self.inclo)
        axnl = em * math.cos(argpm)
        temp = 1.0 / (am * (1.0 - em * em))
        aynl = em * math.sin(argpm) + temp * self.aycof
        xl = mm + argpm + nodem + temp * self.xlcof * axnl
        u = (xl - nodem) % _TWOPI
        eo1 = u
        tem5 = 9999.9
        ktr = 1
        sineo1 = coseo1 = 0.0
        while abs(tem5) >= 1.0e-12 and ktr <= 10:
            sineo1, coseo1 = math.sin(eo1), math.cos(eo1)
            tem5 = 1.0 - coseo1 * axnl - sineo1 * aynl
            tem5 = (u - aynl * coseo1 + axnl * sineo1 - eo1) / tem5
            if abs(tem5) >= 0.95:
                tem5 = 0.95 if tem5 > 0.0 else -0.95
            eo1 += tem5
            ktr += 1
        ecose = axnl * coseo1 + aynl * sineo1
        esine = axnl * sineo1 - aynl * coseo1
        el2 = axnl * axnl + aynl * aynl
        pl = am * (1.0 - el2)
        if pl < 0.0:
            raise SatError("the orbit has decayed")
        rl = am * (1.0 - ecose)
        rdotl = math.sqrt(am) * esine / rl
        rvdotl = math.sqrt(pl) / rl
        betal = math.sqrt(1.0 - el2)
        temp = esine / (1.0 + betal)
        sinu = am / rl * (sineo1 - aynl - axnl * temp)
        cosu = am / rl * (coseo1 - axnl + aynl * temp)
        su = math.atan2(sinu, cosu)
        sin2u = (cosu + cosu) * sinu
        cos2u = 1.0 - 2.0 * sinu * sinu
        temp = 1.0 / pl
        temp1 = 0.5 * _J2 * temp
        temp2 = temp1 * temp
        mrt = rl * (1.0 - 1.5 * temp2 * betal * self.con41) + 0.5 * temp1 * self.x1mth2 * cos2u
        su = su - 0.25 * temp2 * self.x7thm1 * sin2u
        xnode = nodem + 1.5 * temp2 * cosip * sin2u
        xinc = self.inclo + 1.5 * temp2 * cosip * sinip * cos2u
        mvt = rdotl - nm * temp1 * self.x1mth2 * sin2u / _XKE
        rvdot = rvdotl + nm * temp1 * (self.x1mth2 * cos2u + 1.5 * self.con41) / _XKE
        sinsu, cossu = math.sin(su), math.cos(su)
        snod, cnod = math.sin(xnode), math.cos(xnode)
        sini, cosi = math.sin(xinc), math.cos(xinc)
        xmx, xmy = -snod * cosi, cnod * cosi
        ux, uy, uz = xmx * sinsu + cnod * cossu, xmy * sinsu + snod * cossu, sini * sinsu
        vx, vy, vz = xmx * cossu - cnod * sinsu, xmy * cossu - snod * sinsu, sini * cossu
        if mrt < 1.0:
            raise SatError("the orbit has decayed")
        vk = _RE * _XKE / 60.0
        r = (mrt * ux * _RE, mrt * uy * _RE, mrt * uz * _RE)
        v = ((mvt * ux + rvdot * vx) * vk, (mvt * uy + rvdot * vy) * vk, (mvt * uz + rvdot * vz) * vk)
        return r, v


class Satellite:
    """One satellite from its TLE. position(unix) gives TEME km and km/s."""

    def __init__(self, name, l1, l2, use_package=None):
        self.name, self.l1, self.l2 = name, l1, l2
        self.norad = int(l1[2:7])
        self.epoch = tle_epoch(l1)
        use_package = have_sgp4_package() if use_package is None else use_package
        self._pkg = None
        if use_package:
            from sgp4.api import Satrec
            self._pkg = Satrec.twoline2rv(l1, l2)
            self._ne = None
        else:
            self._ne = _NearEarth(l1, l2)

    @property
    def engine(self):
        return "sgp4 package" if self._pkg is not None else "built in"

    def position(self, unix):
        if self._pkg is not None:
            jd = unix / 86400.0 + 2440587.5
            whole = math.floor(jd)
            e, r, v = self._pkg.sgp4(whole, jd - whole)
            if e != 0:
                raise SatError("SGP4 error %d" % e)
            return tuple(r), tuple(v)
        return self._ne.propagate((unix - self.epoch) / 60.0)

    def age_days(self, now=None):
        return tle_epoch_age(self.l1, now)

    def downlink(self):
        """(name, Hz, mode) from DOWNLINKS, or None."""
        return DOWNLINKS.get(self.norad)


# ---- looking from the ground -------------------------------------------------------------------------------

def gmst(unix):
    """Greenwich mean sidereal time in radians (IAU 1982, as SGP4's TEME frame uses)."""
    tut1 = (unix / 86400.0 + 2440587.5 - 2451545.0) / 36525.0
    s = (-6.2e-6 * tut1 ** 3 + 0.093104 * tut1 ** 2
         + (876600.0 * 3600.0 + 8640184.812866) * tut1 + 67310.54841)
    return (s * _DEG / 240.0) % _TWOPI


def observer_ecef(lat, lon, alt_m=0.0):
    la, lo = lat * _DEG, lon * _DEG
    e2 = _F84 * (2.0 - _F84)
    n = _A84 / math.sqrt(1.0 - e2 * math.sin(la) ** 2)
    h = alt_m / 1000.0
    return ((n + h) * math.cos(la) * math.cos(lo), (n + h) * math.cos(la) * math.sin(lo),
            (n * (1.0 - e2) + h) * math.sin(la))


def look(sat, lat, lon, unix, alt_m=0.0):
    """What the kit sees: dict with az, el (degrees), range_km and range_rate_kms (positive going away)."""
    r, v = sat.position(unix)
    g = gmst(unix)
    cg, sg = math.cos(g), math.sin(g)
    x, y, z = cg * r[0] + sg * r[1], -sg * r[0] + cg * r[1], r[2]
    vx = cg * v[0] + sg * v[1] + _OMEGA_E * y
    vy = -sg * v[0] + cg * v[1] - _OMEGA_E * x
    vz = v[2]
    ox, oy, oz = observer_ecef(lat, lon, alt_m)
    dx, dy, dz = x - ox, y - oy, z - oz
    rng = math.sqrt(dx * dx + dy * dy + dz * dz)
    la, lo = lat * _DEG, lon * _DEG
    sla, cla, slo, clo = math.sin(la), math.cos(la), math.sin(lo), math.cos(lo)
    south = sla * clo * dx + sla * slo * dy - cla * dz
    east = -slo * dx + clo * dy
    up = cla * clo * dx + cla * slo * dy + sla * dz
    el = math.degrees(math.asin(max(-1.0, min(1.0, up / rng))))
    az = math.degrees(math.atan2(east, -south)) % 360.0
    rr = (dx * vx + dy * vy + dz * vz) / rng
    return {"az": az, "el": el, "range_km": rng, "range_rate_kms": rr}


def doppler(freq_hz, range_rate_kms):
    """The frequency heard on the ground for a downlink sent on freq_hz."""
    return freq_hz * (1.0 - range_rate_kms / C_KMS)


def doppler_at(sat, freq_hz, lat, lon, unix, alt_m=0.0):
    """(frequency to tune in Hz, shift in Hz) for the downlink at that moment."""
    f = doppler(freq_hz, look(sat, lat, lon, unix, alt_m)["range_rate_kms"])
    return f, f - freq_hz


def passes(sat, lat, lon, start=None, hours=24.0, min_el=0.0, alt_m=0.0, step=30.0, horizon=0.0):
    """Passes over the place in the next `hours` whose highest point reaches min_el: dicts with sat, norad,
    aos, tca, los (Unix seconds), max_el, az_aos, az_tca, az_los, secs, id. Times are to about a second."""
    start = time.time() if start is None else float(start)
    end = start + hours * 3600.0

    def el(t):
        return look(sat, lat, lon, t, alt_m)["el"] - horizon

    def edge(a, b):                       # el(a) and el(b) on either side of zero
        ea = el(a)
        while b - a > 0.5:
            m = 0.5 * (a + b)
            if (el(m) > 0) == (ea > 0):
                a = m
            else:
                b = m
        # Different refresh times bracket the same crossing differently. Settle
        # which second it rounds to before deriving the pass ID from that second.
        boundary = math.floor(a + 0.5) + 0.5
        if a < boundary < b:
            if (el(boundary) > 0) == (ea > 0):
                a = boundary
            else:
                b = boundary
        return 0.5 * (a + b)

    out = []
    t = start
    prev = el(t)
    aos = None
    if prev > 0:
        # Include the whole active pass, even when its peak has already passed.
        # For long or continuously visible orbits retain the window start.
        aos = start
        for seconds in range(30, 1801, 30):
            before = start - seconds
            if el(before) <= 0:
                aos = edge(before, before + 30)
                break
    while t < end:
        t2 = min(t + step, end)
        cur = el(t2)
        if prev <= 0 < cur:
            aos = edge(t, t2)
        elif prev > 0 >= cur and aos is not None:
            los = edge(t, t2)
            out.append(_pass(sat, lat, lon, alt_m, aos, los))
            aos = None
        prev, t = cur, t2
    if aos is not None:
        out.append(_pass(sat, lat, lon, alt_m, aos, end))
    return [p for p in out if p["max_el"] >= min_el]


def _pass(sat, lat, lon, alt_m, aos, los):
    a, b = aos, los
    gr = (math.sqrt(5.0) - 1.0) / 2.0
    while b - a > 1.0:
        c, d = b - gr * (b - a), a + gr * (b - a)
        if look(sat, lat, lon, c, alt_m)["el"] > look(sat, lat, lon, d, alt_m)["el"]:
            b = d
        else:
            a = c
    tca = 0.5 * (a + b)
    top = look(sat, lat, lon, tca, alt_m)
    return {"sat": sat.name, "norad": sat.norad, "aos": round(aos), "tca": round(tca), "los": round(los),
            "max_el": round(top["el"], 1), "az_aos": round(look(sat, lat, lon, aos, alt_m)["az"]),
            "az_tca": round(top["az"]), "az_los": round(look(sat, lat, lon, los, alt_m)["az"]),
            "secs": round(los - aos), "id": "%d-%d" % (sat.norad, round(aos))}


def pass_words(p, now=None):
    """One line for the screen or the CLI."""
    now = time.time() if now is None else now
    when = countdown(p["aos"] - now) if p["aos"] > now else "on now"
    return "%s %s: up to %.0f deg, %s to %s, %d min" % (
        p["sat"], when, p["max_el"], compass(p["az_aos"]), compass(p["az_los"]), round(p["secs"] / 60.0))


def stale_words(sat, now=None):
    age = sat.age_days(now)
    return "orbit data %.0f days old: times may be minutes out" % age if age > STALE_DAYS else ""
