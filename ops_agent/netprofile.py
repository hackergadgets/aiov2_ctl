# SPDX-License-Identifier: MIT
# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
# Ported unchanged in its logic from share/netprofile.py; used by ops_agent/netscan.py.
"""netprofile: one small profile per device from nmap's XML, with flags.   (Spectral, 16 Nov 2026)

Used by netscan.py (the radio app's Network screen). The rules come from the shop's digi-nmap-profile 0.1:
maker (from the hardware address), the names a device gives itself, a system guess, open ports with product
and version, a guess at what the device is, and flags that say why it deserves a deeper look.
The guess and the flags are rules of thumb: a person checks each profile before it goes into a report.
"""
import re
import time
import xml.etree.ElementTree as ET
from xml.sax.saxutils import quoteattr

EXPOSED = {            # port: what it means when open to the whole network
    ('tcp', 21): 'FTP (file transfer without encryption)', ('tcp', 23): 'Telnet (remote login without encryption)',
    ('tcp', 135): 'Windows RPC', ('tcp', 139): 'file sharing (NetBIOS)', ('tcp', 445): 'file sharing (SMB)',
    ('tcp', 512): 'rexec', ('tcp', 513): 'rlogin', ('tcp', 514): 'rsh', ('tcp', 111): 'RPC port mapper',
    ('tcp', 2049): 'NFS file sharing', ('tcp', 3389): 'Remote Desktop', ('tcp', 5900): 'screen sharing (VNC)',
    ('tcp', 5901): 'screen sharing (VNC)', ('tcp', 3283): 'Apple Remote Desktop', ('tcp', 1883): 'MQTT without encryption',
    ('tcp', 5555): 'Android debug bridge', ('tcp', 2375): 'Docker API without encryption', ('tcp', 3306): 'MySQL database',
    ('tcp', 5432): 'PostgreSQL database', ('tcp', 6379): 'Redis database', ('tcp', 27017): 'MongoDB database',
    ('tcp', 9200): 'Elasticsearch', ('tcp', 11211): 'memcached', ('tcp', 7547): 'TR-069 (ISP management)',
    ('udp', 161): 'SNMP answers', ('udp', 69): 'TFTP', ('udp', 623): 'IPMI (server management)',
}
OLD = [                # product pattern, how to read the version, oldest version not flagged, note
    (r'openssh', r'(\d+)\.(\d+)', (8, 0), 'OpenSSH older than 8.0 (2019)'),
    (r'dropbear', r'(\d{4})\.(\d+)', (2020, 0), 'Dropbear SSH from before 2020'),
    (r'dnsmasq', r'(\d+)\.(\d+)', (2, 83), 'dnsmasq older than 2.83 (2021)'),
    (r'nginx', r'(\d+)\.(\d+)', (1, 18), 'nginx older than 1.18 (2020)'),
    (r'apache httpd', r'(\d+)\.(\d+)\.(\d+)', (2, 4, 50), 'Apache httpd older than 2.4.50 (2021)'),
    (r'lighttpd', r'(\d+)\.(\d+)\.(\d+)', (1, 4, 60), 'lighttpd older than 1.4.60 (2021)'),
    (r'miniupnp', r'(\d+)\.(\d+)', (2, 1), 'MiniUPnP older than 2.1 (2018)'),
    (r'portable sdk for upnp|libupnp', r'(\d+)\.(\d+)\.(\d+)', (1, 6, 19), 'UPnP library older than 1.6.19 (2013)'),
    (r'samba', r'(\d+)\.(\d+)', (4, 13), 'Samba older than 4.13 (2020)'),
    (r'openssl', r'(\d+)\.(\d+)\.(\d+)', (1, 1, 1), 'OpenSSL older than 1.1.1 (2018)'),
    (r'vsftpd|proftpd|pure-ftpd', r'(\d+)', (999,), 'an FTP server'),
]
EMBEDDED_WEB = r'goahead|boa|mini_httpd|thttpd|micro_httpd|uhttpd|rompager|allegro'


def escape(text):
    """Text made safe for an XML attribute in double quotes."""
    return quoteattr(text)[1:-1].replace('"', '&quot;')


def ver_tuple(pattern, text):
    m = re.search(pattern, text or '')
    return tuple(int(x) for x in m.groups()) if m else None


def old_software(product, version, extra=''):
    notes = []
    p = (product or '').lower()
    for pat, vpat, floor, note in OLD:
        if re.search(pat, p):
            v = ver_tuple(vpat, version)
            if v is not None and v < floor:
                notes.append('%s: %s %s' % (note, product, version))
    for pat, vpat, floor, note in OLD:      # versions that hide in the extra text, such as "OpenSSL/1.0.1"
        m = re.search(r'(%s)[/ ]v?([\d.]+[a-z]?)' % pat, (extra or '').lower())
        if m and not re.search(pat, p):
            v = ver_tuple(vpat, m.group(2))
            if v is not None and v < floor:
                notes.append('%s: %s' % (note, m.group(0)))
    if re.search(EMBEDDED_WEB, p):
        notes.append('small embedded web server: %s %s' % (product, version or ''))
    return notes


# ---- reading nmap's XML ------------------------------------------------------------------------------

def read_xml(path, hosts):
    """Merge one nmap XML file into hosts (address -> what was seen). A file cut short is read as far as it goes."""
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError:
        text = open(path, encoding='utf-8', errors='replace').read()
        cut = text.rfind('</host>')
        if cut < 0:
            return hosts
        try:
            root = ET.fromstring(text[:cut + 7] + '</nmaprun>')
        except ET.ParseError:
            return hosts
    for h in root.findall('host'):
        st = h.find('status')
        if st is not None and st.get('state') != 'up':
            continue
        ip = mac = vendor = None
        for a in h.findall('address'):
            if a.get('addrtype') == 'ipv4':
                ip = a.get('addr')
            elif a.get('addrtype') == 'mac':
                mac, vendor = a.get('addr'), a.get('vendor')
        if not ip:
            continue
        d = hosts.setdefault(ip, {'ip': ip, 'mac': None, 'vendor': None, 'ports': {}, 'os': [], 'scripts': {},
                                  'sources': []})
        d['sources'].append(path.split('/')[-1])
        if mac:
            d['mac'], d['vendor'] = mac, vendor or d['vendor']
        for p in h.findall('ports/port'):
            state = p.find('state').get('state') if p.find('state') is not None else '?'
            key = '%s/%s' % (p.get('portid'), p.get('protocol'))
            svc = p.find('service')
            scripts = {s.get('id'): (s.get('output') or '').strip() for s in p.findall('script')}
            if state not in ('open', 'open|filtered'):
                continue
            if state == 'open|filtered' and not scripts and not (svc is not None and svc.get('method') == 'probed'):
                continue                                  # a UDP port that simply did not answer
            e = d['ports'].get(key, {})
            new = {'port': int(p.get('portid')), 'proto': p.get('protocol'), 'state': state,
                   'name': svc.get('name') if svc is not None else None,
                   'product': svc.get('product') if svc is not None else None,
                   'version': svc.get('version') if svc is not None else None,
                   'extra': svc.get('extrainfo') if svc is not None else None,
                   'tunnel': svc.get('tunnel') if svc is not None else None,
                   'ostype': svc.get('ostype') if svc is not None else None,
                   'devicetype': svc.get('devicetype') if svc is not None else None,
                   'cpe': [c.text for c in svc.findall('cpe')] if svc is not None else [],
                   'scripts': scripts}
            if e:                                         # keep the richer of two readings
                for k, v in new.items():
                    if k == 'scripts':
                        e['scripts'].update(v)
                    elif v and (not e.get(k) or (k in ('product', 'version', 'extra')
                                                 and len(str(v)) > len(str(e.get(k))))):
                        e[k] = v
                if state == 'open':
                    e['state'] = 'open'
            else:
                e = new
            d['ports'][key] = e
        for m in h.findall('os/osmatch'):
            cls = m.find('osclass')
            d['os'].append({'name': m.get('name'), 'accuracy': int(m.get('accuracy') or 0),
                            'type': cls.get('type') if cls is not None else None,
                            'family': cls.get('osfamily') if cls is not None else None})
        for s in h.findall('hostscript/script'):
            d['scripts'][s.get('id')] = (s.get('output') or '').strip()
    return hosts


# ---- what a device says about itself -----------------------------------------------------------------

def first(pattern, text, flags=re.I | re.M):
    m = re.search(pattern, text or '', flags)
    return m.group(1).strip() if m else None


def self_description(d):
    """Names, models and firmware the device gives out by itself."""
    out = {'names': [], 'model': None, 'firmware': None, 'services': []}
    allscripts = dict(d['scripts'])
    for p in d['ports'].values():
        for k, v in p['scripts'].items():
            allscripts['%s@%s/%s' % (k, p['port'], p['proto'])] = v
    for k, v in allscripts.items():
        sid = k.split('@')[0]
        if sid == 'nbstat':
            n = first(r'NetBIOS name: ([^,]+)', v)
            if n and n != '<unknown>':
                out['names'].append(n)
        elif sid == 'ubiquiti-discovery':
            out['model'] = out['model'] or first(r'product: (.+)', v)
            out['firmware'] = out['firmware'] or first(r'firmware: (.+)', v) or first(r'version: (.+)', v)
            n = first(r'hostname: (.+)', v)
            if n:
                out['names'].append(n)
        elif sid == 'upnp-info':
            out['model'] = out['model'] or first(r'Model Name: (.+)', v) or first(r'Model Descr: (.+)', v)
            n = first(r'^\s*Name: (.+)', v)
            if n:
                out['names'].append(n)
            srv = first(r'Server: (.+)', v)
            if srv:
                out['services'].append('UPnP server: ' + srv)
            man = first(r'Manufacturer: (.+)', v)
            if man:
                out['services'].append('UPnP maker: ' + man)
            mv = first(r'Model Version: (.+)', v)
            if mv:
                out['firmware'] = out['firmware'] or mv
        elif sid == 'dns-service-discovery':
            for m in re.finditer(r'^\s*(\d+)/(tcp|udp) (\S+)', v, re.M):
                out['services'].append('mDNS %s (%s/%s)' % (m.group(3), m.group(1), m.group(2)))
            for key in ('model', 'md', 'am', 'ty', 'rpMd'):
                val = first(r'^\s*%s=(.+)$' % key, v)
                if val and not out['model']:
                    out['model'] = val
            for key in ('fn', 'n', 'name'):
                val = first(r'^\s*%s=(.+)$' % key, v)
                if val:
                    out['names'].append(val)
            fw = first(r'^\s*(?:fv|osvers|vs)=(.+)$', v)      # not srcvers: that is AirPlay's own version
            if fw:
                out['firmware'] = out['firmware'] or fw
        elif sid in ('snmp-sysdescr', 'snmp-info'):
            out['services'].append('SNMP: ' + v.replace('\n', ' ')[:120])
        elif sid == 'ssl-cert':
            cn = first(r'commonName=([^/\n]+)', v)
            if cn:
                out['services'].append('certificate name: ' + cn)
        elif sid == 'http-title':
            t = v.replace('\n', ' ').strip()
            if t and not t.lower().startswith(('site doesn', 'did not follow')):
                out['services'].append('page title: ' + t[:70])
    out['names'] = sorted(set(out['names']))
    out['services'] = sorted(set(out['services']))
    return out


def best_os(d):
    if not d['os']:
        return None
    o = max(d['os'], key=lambda x: x['accuracy'])
    return o if o['accuracy'] >= 85 else None


def port_set(d, proto='tcp'):
    return {p['port'] for p in d['ports'].values() if p['proto'] == proto}


def guess(d, me):
    """What the device probably is, and how sure: 'sure' when the device says so itself."""
    v = (d['vendor'] or '').lower()
    tcp = port_set(d)
    prods = ' '.join('%s %s' % (p.get('product') or '', p.get('extra') or '') for p in d['ports'].values()).lower()
    model = (me['model'] or '')
    svc = ' '.join(me['services']).lower()
    o = best_os(d)
    if model and 'ubiquiti' in v:
        return 'UniFi device: ' + model, 'sure'
    if model:
        return model, 'sure'
    if 'sonos' in v or 'sonos' in svc:
        return 'Sonos speaker', 'likely'
    if 'ubiquiti' in v:
        if 53 in tcp and tcp & {80, 443}:
            return 'UniFi gateway (router)', 'likely'
        if tcp & {8443, 8080}:
            return 'UniFi controller', 'likely'
        return 'UniFi switch or access point', 'likely'
    if 'apple' in v:
        if 62078 in tcp:
            return 'iPhone or iPad', 'likely'
        if tcp & {7000, 7100, 5000, 49152, 49153}:
            return 'Apple TV, HomePod or Mac (AirPlay)', 'likely'
        return 'Apple device', 'guess'
    if 'amazon' in v:
        return 'Amazon Echo or Fire device', 'guess'
    if 'nest' in v or 'google' in v:
        if tcp & {8008, 8009, 8443}:
            return 'Google cast device (Chromecast, Nest speaker or display)', 'likely'
        return 'Google or Nest device', 'guess'
    if 'philips lighting' in v or 'signify' in v:
        return 'Philips Hue bridge', 'likely'
    if 'august' in v:
        return 'August lock bridge', 'likely'
    if 'ecobee' in v:
        return 'ecobee thermostat', 'likely'
    if 'irobot' in v:
        return 'iRobot vacuum', 'likely'
    if 'ge appliances' in v or 'haier' in v:
        return 'GE appliance (Wi-Fi module)', 'likely'
    if 'silicondust' in v:
        return 'HDHomeRun TV tuner', 'likely'
    if 'tp-link' in v:
        return 'TP-Link smart-home or network device', 'guess'
    if 'espressif' in v:
        return 'smart-home device with an Espressif Wi-Fi chip', 'guess'
    if tcp & {5900, 3283, 88} and 22 in tcp and (tcp & {5000, 7000}):
        return 'Mac (remote login, screen sharing, AirPlay)', 'likely'
    if tcp & {139, 445} and 22 in tcp and ('ubuntu' in prods or 'debian' in prods or 'samba' in prods):
        return 'Linux server with file sharing', 'likely'
    if tcp & {135, 3389} or 'microsoft' in prods:
        return 'Windows computer', 'likely'
    if o and o['type']:
        return '%s (%s)' % (o['type'], o['name']), 'guess'
    if d['vendor']:
        return 'device by ' + d['vendor'], 'guess'
    return None, 'unknown'


def flags(d, me):
    f = []
    year = time.gmtime().tm_year
    for p in d['ports'].values():
        f += old_software(p.get('product'), p.get('version'),
                          '%s %s' % (p.get('extra') or '', p['scripts'].get('http-server-header', '')))
        key = (p['proto'], p['port'])
        if key in EXPOSED and p['state'] == 'open':
            f.append('open to the network: %s (%s/%s)' % (EXPOSED[key], p['port'], p['proto']))
        hk = p['scripts'].get('ssh-hostkey', '')
        for m in re.finditer(r'^\s*(\d+) \S+ \((RSA|DSA)\)', hk, re.M):
            if m.group(2) == 'DSA' or int(m.group(1)) < 2048:
                f.append('weak SSH identity key: %s-bit %s' % (m.group(1), m.group(2)))
        cert = p['scripts'].get('ssl-cert', '')
        bits = first(r'Public Key bits: (\d+)', cert)
        ktype = first(r'Public Key type: (\w+)', cert) or ''
        if bits and ktype.lower() == 'rsa' and int(bits) < 2048:
            f.append('weak certificate key: %s-bit RSA (%s/%s)' % (bits, p['port'], p['proto']))
        na = first(r'Not valid after:\s+(\d{4})-', cert)
        if na and int(na) < year:
            f.append('certificate expired in %s (%s/%s)' % (na, p['port'], p['proto']))
        if 'sslv2' in p['scripts'] and 'supported' in p['scripts']['sslv2'].lower():
            f.append('SSLv2 offered (%s/%s)' % (p['port'], p['proto']))
        if 'sshv1' in p['scripts'] and 'true' in p['scripts']['sshv1'].lower():
            f.append('SSH protocol 1 offered')
        where = '(%s/%s)' % (p['port'], p['proto'])                  # what the deep scan's extra scripts show
        smb = p['scripts'].get('smb-protocols', '')
        if 'SMBv1' in smb or 'NT LM 0.12' in smb:
            f.append('old file-sharing protocol SMBv1 offered %s' % where)
        weak = sorted(set(re.findall(r'\b(diffie-hellman-group1-sha1|arcfour(?:128|256)?|3des-cbc|blowfish-cbc|cast128-cbc|'
                                     r'hmac-md5(?:-96)?)(?![\w-])', p['scripts'].get('ssh2-enum-algos', ''))))
        if weak:
            f.append('old SSH algorithms offered: %s %s' % (', '.join(weak), where))
        rdp = p['scripts'].get('rdp-enum-encryption', '')
        if 'Native RDP: SUCCESS' in rdp:
            f.append('Remote Desktop accepts its old security layer, without Network Level Authentication %s' % where)
        if re.search(r'(40|56)-bit RC4: SUCCESS', rdp):
            f.append('Remote Desktop offers weak encryption (40 or 56-bit RC4) %s' % where)
    g, _sure = guess(d, me)
    if g is None and d['ports']:
        f.append('could not be identified, and has open ports')
    if any(x.startswith('open to the network: FTP') for x in f):     # said once is enough
        f = [x for x in f if not x.startswith('an FTP server')]
    return sorted(set(f))


def build(files, never=(), own=()):
    """Profiles from nmap XML files, sorted by address. Never-touch addresses are left out; the kit is marked."""
    hosts = {}
    for f in files:
        read_xml(f, hosts)
    never, own, out = set(never), set(own), []
    for ip in sorted(hosts, key=lambda x: tuple(int(n) for n in x.split('.'))):
        d = hosts[ip]
        if ip in never:
            continue
        me = self_description(d)
        g, sure = guess(d, me)
        o = best_os(d)
        out.append({'ip': ip, 'maker': d['vendor'], 'mac': d['mac'], 'is_kit': ip in own, 'guess': g,
                    'confidence': sure, 'names': me['names'], 'model': me['model'], 'firmware': me['firmware'],
                    'says': me['services'], 'os': ('%s (%d%%)' % (o['name'], o['accuracy'])) if o else None,
                    'ports': sorted(d['ports'].values(), key=lambda p: (p['proto'], p['port'])),
                    'flags': [] if ip in own else flags(d, me), 'sources': sorted(set(d['sources']))})
        if not any(src.startswith(('profile-', 'deep-')) for src in out[-1]['sources']):
            # only a search and a plain port check so far: "could not be identified" would be said too early
            out[-1]['flags'] = [f for f in out[-1]['flags'] if not f.startswith('could not be identified')]
    return out
