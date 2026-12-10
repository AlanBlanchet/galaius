"""Authenticode for every Windows program file we ship (exe, dll, pyd), signed where it is built: one signer, its
backend read from the environment.

    authenticode.py sign FILE...    sign each in place, then refuse unless each carries a signature
    authenticode.py check PATH...   list every Windows program file under PATH that carries no signature (exit 1 if
                                    any); an NSIS installer is opened with 7-Zip, so what it lays down is checked too

The backend is a jsign key store (https://ebourg.github.io/jsign/), each value from `GALAIUS_SIGN_<KEY>`:
  STORETYPE unset   nothing is signed and nothing fails (`sign` says so)
  TRUSTEDSIGNING    Microsoft Artifact Signing: KEYSTORE the account's endpoint (weu.codesigning.azure.net), ALIAS
                    <account>/<certificate profile>, STOREPASS an access token for https://codesigning.azure.net
  ESIGNER           SSL.com eSigner: ALIAS the credential id, STOREPASS <username>|<password>, KEYPASS the base64
                    TOTP secret
  SIGNPATH          SignPath: KEYSTORE the organization id, ALIAS <project slug>/<signing policy slug>, STOREPASS an
                    API token
  PKCS12            a .p12 file (KEYSTORE, STOREPASS): tests only, Windows trusts no certificate made by us
  CERTFILE, TSAURL  optional: the chain for stores that return none; the RFC 3161 timestamp server
The jar is `GALAIUS_JSIGN_JAR`, run by the `java` of JAVA_HOME or PATH. Stdlib only."""

import argparse
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

KEYS = ("STORETYPE", "KEYSTORE", "ALIAS", "STOREPASS", "KEYPASS", "CERTFILE", "TSAURL")
TIMESTAMPS = {"TRUSTEDSIGNING": "http://timestamp.acs.microsoft.com"}
TIMESTAMP = "http://timestamp.digicert.com"
#: WIN_CERTIFICATE's wCertificateType for an Authenticode (PKCS #7 SignedData) signature.
PKCS_SIGNED_DATA = 2
#: Where an NSIS installer's data starts: its first header carries this after a 4-byte flags word.
NSIS = b"\xef\xbe\xad\xdeNullsoftInst"


class Refused(Exception):
    pass


def say(line: str) -> None:
    print(f"[authenticode] {line}", file=sys.stderr, flush=True)


def _directory(data: bytes) -> tuple[int, int] | None:
    """The PE's certificate table (data directory 4) as (file offset, size); None when `data` is no Windows program."""
    if len(data) < 0x40 or data[:2] != b"MZ":
        return None
    header = struct.unpack_from("<I", data, 0x3C)[0]
    if header + 26 > len(data) or data[header:header + 4] != b"PE\0\0":
        return None
    optional = header + 24
    start = {0x10B: 96, 0x20B: 112}.get(struct.unpack_from("<H", data, optional)[0])   # PE32, PE32+
    if start is None or optional + start + 5 * 8 > len(data):
        return None
    directories = optional + start
    if struct.unpack_from("<I", data, directories - 4)[0] <= 4:
        return (0, 0)
    return struct.unpack_from("<II", data, directories + 4 * 8)


def portable(data: bytes) -> bool:
    """A Windows program file (exe, dll, pyd...), read by content, never by name."""
    return _directory(data) is not None


def signed(data: bytes) -> bool:
    """`data` carries an Authenticode signature (its validity is the signer's and Windows' to judge)."""
    found = _directory(data)
    if not found or not found[1]:
        return False
    offset, size = found
    if offset + 8 > len(data) or offset + size > len(data):
        return False
    length, _revision, kind = struct.unpack_from("<IHH", data, offset)
    return kind == PKCS_SIGNED_DATA and 8 < length <= size


def programs(root: Path) -> list[Path]:
    """Every Windows program file under `root` (or `root` itself), in a stable order."""
    paths = [root] if root.is_file() else sorted(path for path in root.rglob("*") if path.is_file() and not path.is_symlink())
    return [path for path in paths if _head_is_program(path)]


def _head_is_program(path: Path) -> bool:
    with path.open("rb") as file:
        head = file.read(4096)
    if head[:2] != b"MZ":
        return False
    offset = struct.unpack_from("<I", head, 0x3C)[0] if len(head) >= 0x40 else 0
    if offset + 0x200 > len(head):
        with path.open("rb") as file:
            head = file.read(offset + 0x200)
    return portable(head)


def _seven_zip() -> str | None:
    for candidate in (shutil.which("7z"), shutil.which("7z.exe"), r"C:\Program Files\7-Zip\7z.exe"):
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def unsigned(paths: Iterable[Path]) -> list[str]:
    """Every Windows program file under `paths` without a signature; inside an NSIS installer, as `<installer>!<file>`."""
    missing = []
    for root in paths:
        for path in programs(root):
            data = path.read_bytes()
            if not signed(data):
                missing.append(str(path))
            if NSIS in data:
                missing += [f"{path}!{inner}" for inner in _inside(path)]
    return missing


def _inside(installer: Path) -> list[str]:
    """The unsigned Windows program files an NSIS installer lays down (its program, its plugins), opened by 7-Zip."""
    tool = _seven_zip()
    if tool is None:
        raise Refused(f"7-Zip is needed to look inside {installer.name}: none found")
    with tempfile.TemporaryDirectory() as scratch:
        subprocess.run([tool, "x", "-y", f"-o{scratch}", str(installer)], check=True, stdout=subprocess.DEVNULL)
        return [str(path.relative_to(scratch)).replace("\\", "/") for path in programs(Path(scratch)) if not signed(path.read_bytes())]


@dataclass(frozen=True)
class Signer:
    """One key store, or none (`config` empty): what `sign` signs with."""

    config: Mapping[str, str]
    jar: Path | None = None

    @classmethod
    def from_environment(cls, environ: Mapping[str, str] = os.environ) -> "Signer":
        config = {key: value for key in KEYS if (value := environ.get(f"GALAIUS_SIGN_{key}", "").strip())}
        if not config.get("STORETYPE") or config["STORETYPE"].lower() == "none":
            return cls({})
        missing = [key for key in ("STOREPASS",) if key not in config]
        if missing:
            raise Refused(f"GALAIUS_SIGN_STORETYPE={config['STORETYPE']} needs GALAIUS_SIGN_{', GALAIUS_SIGN_'.join(missing)}")
        jar = Path(environ.get("GALAIUS_JSIGN_JAR", ""))
        if not jar.is_file():
            raise Refused(f"GALAIUS_SIGN_STORETYPE={config['STORETYPE']} needs the jsign jar at GALAIUS_JSIGN_JAR (none at {jar or 'unset'})")
        return cls(config, jar)

    @property
    def backend(self) -> str:
        return self.config.get("STORETYPE", "none").upper()

    def command(self) -> list[str]:
        """This process's command that signs the files it is given: NSIS's `!uninstfinalize` and `!finalize` run it."""
        return [sys.executable, str(Path(__file__).resolve()), "sign"]

    def sign(self, files: Iterable[Path]) -> list[Path]:
        """Each file signed in place (any signature it had replaced); [] and nothing changed without a backend."""
        files = [Path(file) for file in files]
        if not self.config:
            say(f"no signing backend (GALAIUS_SIGN_STORETYPE unset): {len(files)} file(s) stay unsigned")
            return []
        not_programs = [str(file) for file in files if not portable(file.read_bytes())]
        if not_programs:
            raise Refused(f"not Windows program files: {', '.join(not_programs)}")
        java = shutil.which("java", path=str(Path(os.environ["JAVA_HOME"], "bin"))) if os.environ.get("JAVA_HOME") else shutil.which("java")
        if not java:
            raise Refused("no java (JAVA_HOME or PATH) to run jsign")
        store = self.backend
        command = [str(java), "-jar", str(self.jar), "--storetype", store, "--storepass", "env:GALAIUS_SIGN_STOREPASS",
                   "--tsaurl", self.config.get("TSAURL") or TIMESTAMPS.get(store, TIMESTAMP), "--tsmode", "RFC3161",
                   "--alg", "SHA-256", "--name", "Galaius", "--url", "https://galaius.ai", "--replace"]
        for key, option in (("KEYSTORE", "--keystore"), ("ALIAS", "--alias"), ("CERTFILE", "--certfile")):
            if self.config.get(key):
                command += [option, self.config[key]]
        if self.config.get("KEYPASS"):
            command += ["--keypass", "env:GALAIUS_SIGN_KEYPASS"]
        environment = {**os.environ, "GALAIUS_SIGN_STOREPASS": self.config["STOREPASS"], "GALAIUS_SIGN_KEYPASS": self.config.get("KEYPASS", "")}
        with tempfile.TemporaryDirectory() as scratch:
            listed = Path(scratch) / "files.txt"
            listed.write_text("".join(f"{file.resolve()}\n" for file in files), encoding="utf-8")
            done = subprocess.run([*command, f"@{listed}"], env=environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  text=True, check=False, timeout=1800)
        for line in done.stdout.splitlines():
            say(line)
        if done.returncode != 0:
            raise Refused(f"jsign exited {done.returncode}")
        left = [str(file) for file in files if not signed(file.read_bytes())]
        if left:
            raise Refused(f"signed by jsign yet without a signature: {', '.join(left)}")
        say(f"signed {len(files)} file(s) with {store}")
        return files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("verb", choices=("sign", "check"))
    parser.add_argument("paths", nargs="+", type=Path)
    arguments = parser.parse_args(argv)
    try:
        if arguments.verb == "sign":
            Signer.from_environment().sign(arguments.paths)
            return 0
        missing = unsigned(arguments.paths)
        for line in missing:
            print(f"unsigned: {line}")
        return 1 if missing else 0
    except Refused as refusal:
        say(f"REFUSED: {refusal}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
