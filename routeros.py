import json
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile
import time
import zipfile

from lab_store import sha256_file
from rsc_adapt import adapt_rsc_for_chr


IMAGE_FILE = 'chr-7.25.2.img'
IMAGE_URL = f'https://download.mikrotik.com/routeros/7.25.2/{IMAGE_FILE}.zip'
IMAGE_ZIP_HASH = 'b0df0acb3f2070fb94d9e30bd8a8566bb622034786bb4f759f837cf2aa05bacb'
IMAGE_RAW_HASH = '18ccb9a61c92a220a1f55f6077f7da3601f02b45eadf9c255b6038ac0e6b322b'
ANSI = re.compile(rb'\x1b\[[0-?]*[ -/]*[@-~]|\x1b[()][A-Z0-9]|\x1bc')
PROMPT = re.compile(rb'\[[^@\r\n\]]+@[^\r\n\]]+\] [^\r\n]*> *$')


def sha256(path):
    return sha256_file(path)


def portable_export(raw):
    """Keep user commands intact and remove the management items provisioned by the lab."""
    output, pending, section = [], [], ''
    tokens = re.compile(r'(?:[^\s"]|"(?:\\.|[^"\\])*")+')
    virtual = re.compile(r'lab-mgmt|lab-(?:dummy|tmp)-\d+')
    management_services = {'www': '80', 'www-ssl': '443', 'winbox': '8291',
                           'api': '8728', 'api-ssl': '8729', 'ssh': '22'}
    for line in raw.splitlines():
        pending.append(line)
        if line.endswith('\\'):
            continue
        logical = ' '.join(part[:-1].rstrip() if part.endswith('\\') else part.strip() for part in pending)
        original, pending = pending, []
        if re.fullmatch(r'/[a-z][\w-]*(?:[ /][a-z][\w-]*)*', logical):
            section = logical.replace('/', ' ').strip()
            output.extend(original)
            continue
        if logical.startswith('#'):
            if not re.match(r'^# (?:serial number|software id)\b|^# .* by RouterOS\b', logical):
                output.extend(original)
            continue
        words = tokens.findall(logical)
        fields = {key: value.strip('"') for word in words if '=' in word for key, value in [word.split('=', 1)]}
        if section == 'interface ethernet' and virtual.fullmatch(fields.get('name', '')):
            continue
        if section == 'ip address' and fields.get('interface') == 'lab-mgmt' and fields.get('address') == '10.77.0.15/24':
            continue
        if section == 'certificate' and fields.get('name') in ('lab-ca', 'lab-web'):
            continue
        if section == 'file' and re.fullmatch(r'lab-start(?:-p\d+)?\.rsc', fields.get('name', '')):
            continue
        if section == 'ip service' and len(words) > 1 and words[0] == 'set' and words[1] in management_services:
            addresses = fields.get('address', '').split(',')
            if '10.77.0.2/32' in addresses or fields.get('certificate') == 'lab-web':
                updated = words[:2]
                for word in words[2:]:
                    if word.startswith('address=') and '10.77.0.2/32' in addresses:
                        remaining = ','.join(a for a in addresses if a != '10.77.0.2/32')
                        if remaining:
                            updated.append(f'address={remaining}')
                    elif word.startswith('certificate=') and fields.get('certificate') == 'lab-web':
                        continue
                    else:
                        updated.append(word)
                defaults = {'disabled=no', f'port={management_services[words[1]]}'}
                if any(word not in defaults for word in updated[2:]):
                    output.append(' '.join(updated))
                continue
        output.extend(original)
    return output + pending


def ensure_image(state, archive):
    raw = state / IMAGE_FILE
    if raw.is_file() and sha256(raw) == IMAGE_RAW_HASH:
        return raw
    with tempfile.TemporaryDirectory(dir=state) as folder:
        work = Path(folder)
        if archive is None:
            archive = work / (IMAGE_FILE + '.zip')
            print('Downloading the official MikroTik CHR 7.25.2 image (44 MiB).', flush=True)
            subprocess.run([
                'curl', '--fail', '--location', '--retry', '2', '--connect-timeout', '15',
                '--max-time', '180', '--output', str(archive), IMAGE_URL,
            ], check=True)
        if sha256(archive) != IMAGE_ZIP_HASH:
            raise RuntimeError(f'SHA-256 mismatch for {archive}. Use the official CHR 7.25.2 raw disk ZIP.')
        tmp_raw = work / IMAGE_FILE
        with zipfile.ZipFile(archive) as z, z.open(IMAGE_FILE) as source, tmp_raw.open('wb') as target:
            shutil.copyfileobj(source, target)
        if sha256(tmp_raw) != IMAGE_RAW_HASH:
            raise RuntimeError('The extracted CHR image failed its SHA-256 check.')
        tmp_raw.replace(raw)
    return raw


def qmp(path, command, arguments=None):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(4)
        sock.connect(str(path))
        with sock.makefile('rwb') as stream:
            greeting = json.loads(stream.readline())
            if 'QMP' not in greeting:
                raise RuntimeError(f'{path.stem}: unexpected QMP greeting')
            for call in ({'execute': 'qmp_capabilities'}, {'execute': command, 'arguments': arguments or {}}):
                stream.write(json.dumps(call).encode() + b'\n')
                stream.flush()
                while True:
                    response = json.loads(stream.readline())
                    if 'error' in response:
                        raise RuntimeError(f'{path.stem}: {response["error"]["desc"]}')
                    if 'return' in response:
                        break
            return response['return']


class RouterConsole:
    def __init__(self, path, password=''):
        self.path = path
        self.password = password
        self.node = path.stem

    def __enter__(self):
        self.socket = socket.socket(socket.AF_UNIX)
        self.socket.settimeout(0.35)
        try:
            self.socket.connect(str(self.path))
            self.synchronize()
        except BaseException:
            self.socket.close()
            raise
        return self

    def __exit__(self, *exc):
        self.socket.close()

    def read(self, test, timeout):
        data = bytearray()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                chunk = self.socket.recv(65536)
            except TimeoutError:
                continue
            if not chunk:
                raise RuntimeError(f'{self.node}: serial console disconnected')
            data.extend(chunk)
            norm = ANSI.sub(b'', data)
            if test(norm):
                return norm
        return ANSI.sub(b'', data)

    def synchronize(self):
        replies = (
            (re.compile(rb'Login:\s*$', re.I), b'admin+ct\r'),
            (re.compile(rb'Password:\s*$', re.I), self.password.encode() + b'\r'),
            (re.compile(rb'\[Y/n\]:?\s*$', re.I), b'n\r'),
            (re.compile(rb'new password>\s*$', re.I), b'\x03'),
            (re.compile(rb'-- \[Q quit[^\r\n]*\s*$', re.I), b'q'),
        )
        self.socket.sendall(b'\x03\r')
        limit = time.monotonic() + 480
        last = b''
        login_started = False
        while time.monotonic() < limit:
            last = self.read(lambda data: PROMPT.search(data) or any(prompt.search(data) for prompt, _ in replies), 8)
            if PROMPT.search(last):
                self.read(lambda _: False, 0.45)
                return
            response = next((response for prompt, response in replies if prompt.search(last)), None)
            if response is not None:
                self.socket.sendall(response)
                login_started = True
            elif not login_started:
                self.socket.sendall(b'\r')
        raise RuntimeError(f'{self.node}: no RouterOS console prompt ({last[-200:]!r})')

    def run(self, command, timeout=40, result_prefix=None):
        def complete(data):
            if b'\n' not in data or not PROMPT.search(data):
                return False
            return result_prefix is None or any(line.startswith(result_prefix) for line in data.splitlines())

        self.socket.sendall(command.encode() + b'\r')
        result = self.read(complete, timeout)
        if not complete(result):
            raise RuntimeError(f'{self.node}: command timed out: {command.split()[0]}')
        return result.decode(errors='replace').replace('\r', '')


    def expect(self, command, marker, timeout=60):
        result = self.run(command, timeout)
        if marker not in result.splitlines():
            raise RuntimeError(f'{self.node}: {command.split()[0]}: {result[-700:]}')

    def sign_certificate(self, name, ca=None):
        signer = f' ca={ca}' if ca else ''
        self.expect(f':do {{ /certificate/sign {name}{signer}; :put "LAB-OK" }}', 'LAB-OK', timeout=120)
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            result = self.run(f':put ("LAB-FINGERPRINT=" . [:len [/certificate/get [find name={name}] fingerprint]])')
            if 'LAB-FINGERPRINT=64' in result.splitlines():
                return
            time.sleep(2)
        raise RuntimeError(f'{self.node}: {name} signing did not finish')

    def wait_for_nics(self, count):
        for _ in range(50):
            info = self.run(':put ("LAB-" . "NICS=" . [:len [/interface/ethernet/find where !(mac-address~"52:54:00:FE:")]])',
                            result_prefix=b'LAB-NICS=')
            if f'LAB-NICS={count}' in info.splitlines():
                return
            time.sleep(2)
        raise RuntimeError(f'{self.node}: CHR не обнаружил {count} Ethernet-интерфейсов')

    def configure_ports(self, ports, management_mac, port_names=None):
        names = port_names or {}
        interfaces = {
            'lab-mgmt': management_mac,
            **{names.get(str(port)) or names.get(port) or f'ether{port}': mac for port, mac in ports.items()},
        }
        self.wait_for_nics(len(interfaces))
        self.expect(':do { :local d 0; :foreach i in=[/interface/ethernet/find where mac-address~"52:54:00:FE:"] '
                    'do={ :set d ($d + 1); /interface/ethernet/set $i name=("lab-dummy-" . $d) disabled=yes }; '
                    ':put "LAB-OK" }', 'LAB-OK')
        self.expect(':do { :local n 0; :foreach i in=[/interface/ethernet/find where !(mac-address~"52:54:00:FE:")] '
                    'do={ :set n ($n + 1); /interface/ethernet/set $i name=("lab-tmp-" . $n) }; '
                    ':put "LAB-OK" }', 'LAB-OK')
        items = list(interfaces.items())
        for start in range(0, len(items), 10):
            batch = '; '.join(
                f'/interface/ethernet/set [find mac-address="{mac.upper()}"] name="{name}"'
                for name, mac in items[start:start + 10]
            )
            self.expect(f':do {{ {batch}; :put "LAB-OK" }}', 'LAB-OK')

    def enable_management(self, tls=True):
        commands = [
            '/ip/service/set [find name=www] disabled=no address=10.77.0.2/32 port=80',
            '/ip/service/set [find name=winbox] disabled=no address=10.77.0.2/32 port=8291',
            '/ip/service/set [find name=api] disabled=no address=10.77.0.2/32 port=8728',
            '/ip/service/set [find name=ssh] disabled=no address=10.77.0.2/32 port=22',
        ]
        for command in commands:
            self.expect(f':do {{ {command}; :put "LAB-OK" }}', 'LAB-OK')
        if tls:
            cert_check = self.run(':put ("LAB-CERT=" . [:len [/certificate/find name=lab-web]])')
            if 'LAB-CERT=1' in cert_check.splitlines():
                for command in (
                    '/ip/service/set [find name=www-ssl] disabled=no address=10.77.0.2/32 certificate=lab-web port=443',
                    '/ip/service/set [find name=api-ssl] disabled=no address=10.77.0.2/32 certificate=lab-web port=8729',
                ):
                    self.expect(f':do {{ {command}; :put "LAB-OK" }}', 'LAB-OK')

    @staticmethod
    def _escape_ros_string(text):
        escaped = text.replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n')
        return escaped.replace('$', '\\$').replace('\t', '\\t')

    def _upload_and_import_part(self, source, filename):
        existing = f'[/file/find where name={filename}]'
        self.run(f':if ([:len {existing}] > 0) do={{ /file/remove {existing} }}')
        chunk_size = 1000
        chunks = [source[i:i + chunk_size] for i in range(0, len(source), chunk_size)] or ['']
        try:
            first_quoted = self._escape_ros_string(chunks[0])
            self.run(f'/file/add type=file name={filename} contents="{first_quoted}"', timeout=120)
            for chunk in chunks[1:]:
                quoted = self._escape_ros_string(chunk)
                self.run(f'/file/set {existing} contents=([/file/get {existing} contents] . "{quoted}")', timeout=120)
            length = self.run(f':put ("LAB-IMPORT=" . [:len [/file/get {existing} contents]])')
            if f'LAB-IMPORT={len(source.encode("utf-8"))}' not in length.splitlines():
                raise RuntimeError(f'не удалось загрузить весь файл {filename} в RouterOS')
            self.import_rsc(filename)
        finally:
            self.run(f':if ([:len {existing}] > 0) do={{ /file/remove {existing} }}')

    def import_rsc(self, filename):
        prefix = 'LAB-IMPORT-RESULT='
        # The serial console echoes and wraps commands. Only the output may spell the complete prefix.
        command = (f':onerror importErr in={{ /import file-name={filename}; :put ("LAB-IMPORT-" . "RESULT=ok") }} '
                   'do={ :put ("LAB-IMPORT-" . "RESULT=error: " . $importErr) }')
        result = self.run(command, timeout=300, result_prefix=prefix.encode())
        outcome = next(line[len(prefix):] for line in result.splitlines() if line.startswith(prefix))
        if outcome != 'ok':
            raise RuntimeError(f'ошибка импорта {filename}: {outcome}')

    def import_uploaded_script(self, filename):
        try:
            self.import_rsc(filename)
        finally:
            self.run(f'/file/remove [find name={filename}]')

    def import_script(self, source, filename):
        max_part = 24000
        if len(source.encode('utf-8')) <= max_part:
            self._upload_and_import_part(source, filename)
            return
        # Split large scripts on newline boundaries while preserving RouterOS menu context.
        parts, current, cur_len = [], [], 0
        menu_ctx = ''
        brace_depth = 0
        for line in source.splitlines(keepends=True):
            s = line.strip()
            is_menu_header = bool(re.fullmatch(r'/[a-z0-9-]+(?:\s+[a-z0-9-]+)*', s))
            line_len = len(line.encode('utf-8'))
            can_split = brace_depth == 0 and (
                (current and cur_len + line_len > max_part)
                or (is_menu_header and cur_len > max_part * 0.75)
            )
            if can_split:
                parts.append(''.join(current))
                current, cur_len = [], 0
                if not s.startswith('/') and menu_ctx:
                    hdr = menu_ctx + '\n'
                    current.append(hdr)
                    cur_len += len(hdr.encode('utf-8'))
            if is_menu_header:
                menu_ctx = s
            elif s.startswith('/') and brace_depth == 0:
                menu_ctx = ''
            brace_depth += s.count('{') - s.count('}')
            if brace_depth < 0:
                brace_depth = 0
            current.append(line)
            cur_len += line_len
        if current:
            parts.append(''.join(current))
        stem = filename[:-4] if filename.endswith('.rsc') else filename
        for idx, part in enumerate(parts, 1):
            part_name = filename if len(parts) == 1 else f'{stem}-p{idx}.rsc'
            self._upload_and_import_part(part, part_name)

    def provision(self, name, config, password, ports=8):
        if config is not None:
            adapted = adapt_rsc_for_chr(config.read_text(encoding='utf-8'), ports=ports)
            self.import_script(adapted, 'lab.rsc')
        setup = (
            f'/system/identity/set name={name}',
            '/ip/address/add address=10.77.0.15/24 interface=lab-mgmt comment=lab-web',
            f'/certificate/add name=lab-ca common-name={name}-lab-ca days-valid=3650 '
            'key-usage=key-cert-sign,crl-sign',
            f'/certificate/add name=lab-web common-name={name} days-valid=3650 '
            'key-usage=digital-signature,key-encipherment,tls-server',
        )
        self.enable_management(tls=False)
        for command in setup:
            self.expect(f':do {{ {command}; :put "LAB-OK" }}', 'LAB-OK', timeout=120)
        self.sign_certificate('lab-ca')
        self.sign_certificate('lab-web', ca='lab-ca')
        self.enable_management(tls=True)
        self.expect(f':do {{ /user/set [find name=admin] password="{password}"; :put "LAB-OK" }}', 'LAB-OK')
