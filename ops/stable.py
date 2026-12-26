"""Build the canonical release statement or verify the actual signed installation."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src import release  # noqa: E402


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def sha(body):
    return hashlib.sha256(body).hexdigest()


def scan(blobs):
    """Scan all reachable changes and extracted contents. Only accept the exact public workflow digest."""
    with tempfile.TemporaryDirectory() as work:
        directory = Path(work)
        for name, body in blobs.items():
            label = name.split("/", 1)[0]
            if name.endswith((".zip", ".whl")):
                import io
                with zipfile.ZipFile(io.BytesIO(body)) as archive:
                    require(sum(i.file_size for i in archive.infolist()) < 16*1024*1024, "Archive size")
                    for entry in archive.infolist():
                        path = directory / label / entry.filename
                        require(directory in path.resolve().parents and ".." not in path.parts, "Archive path")
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_bytes(archive.read(entry))
            else:
                (directory / label).write_bytes(body)
        for mode, target in (("git", ROOT), ("dir", directory)):
            report = directory.parent / (directory.name + "-" + mode + ".json")
            try:
                cmd = ["gitleaks",mode,"--redact=100","--ignore-gitleaks-allow","--no-banner",
                       "--exit-code","42","--report-path",str(report)]
                if mode == "git":
                    cmd.append("--log-opts=--all --full-history -m")
                rc = subprocess.run(cmd+[str(target)], cwd=work, timeout=180).returncode
                if rc == 0:
                    continue
                require(rc == 42 and report.is_file(),"Scanner failed")
                results = json.loads(report.read_bytes())
                require(bool(results), "Missing report")
                for finding in results:
                    line = finding["StartLine"]
                    require(finding["RuleID"] == "generic-api-key" and line == finding["EndLine"] and line > 0,
                            "Review flagged content")
                    if mode == "git":
                        require(finding["File"] == "src/release.py" and re.fullmatch("[0-9a-f]{40}",finding["Commit"]),
                                "Review history")
                        data = subprocess.check_output(["git","-C",str(ROOT),"show",
                                                        finding["Commit"]+":src/release.py"])
                    else:
                        path = directory / "client.zip/src/release.py"
                        require((directory / finding["File"]).resolve() == path, "Review archive")
                        data = path.read_bytes()
                    require(data.decode().splitlines()[line-1] == 'ROOT_KEY = "' + release._WORKFLOW_PIN + '"',
                            "Unexpected finding")
            finally:
                report.unlink(missing_ok=True)


def check(directory, version, commit, sequence, build):
    require(version == release.VERSION and release.semver(version) >= (2,2,0), "Version mismatch")
    require(re.fullmatch(r"[a-f0-9]{40}",commit) and sequence>0, "Invalid release reference")
    require(release.ROOT_KEY == release._WORKFLOW_PIN and release.verify_source(ROOT), "Source mismatch")
    names = {"client.zip","embed.zip","openapi.yaml","SHA256SUMS","SHA256SUMS.all",
             f"proxy_soxy_embed-{version}-py3-none-any.whl"}
    require({p.name for p in directory.iterdir()} == (names if build else names|{"manifest.json"}),"Asset set")
    blobs = {name:(directory/name).read_bytes() for name in sorted(names)}
    hashes = {name:sha(body) for name,body in blobs.items()}
    for name in ("SHA256SUMS","SHA256SUMS.all"):
        wanted = sorted(names-{"SHA256SUMS","SHA256SUMS.all"}) if name.endswith(".all") else ["client.zip"]
        require(blobs[name] == "".join(hashes[n]+"  "+n+"\n" for n in wanted).encode(),"Checksum mismatch")
    raw = blobs["client.zip"]
    if build:
        scan(blobs)
        with zipfile.ZipFile(directory/"client.zip") as z:
            files = {f:z.read(f) for f in release.FILES}
        require(release.package(files) == raw and release.digest_sources(files) == release.SOURCE_DIGEST,
                "Invalid package")
        now = int(time.time())
        notes = json.loads((ROOT/"ops"/"notes.json").read_bytes())
        require(set(notes)=={"ru","en"} and all(0<len(s.strip())<=1200 for s in notes.values()),"Release notes")
        m = dict(version=version,sequence=sequence,commit=commit,generation=1,issued=now,released=now,
                 expires=now+3650*86400,python="3.12",api=release.API_VERSION,minimum="2.2.0",
                 notes=notes,paused=False,revoked=[],size=len(raw),sha256=hashes["client.zip"],
                 files={p:sha(data) for p,data in files.items()},artifacts=hashes)
        release.unpack(m,raw)
        (directory/"unsigned.json").write_bytes(release.canonical(m))
    else:
        body = (directory/"manifest.json").read_bytes()
        envelope = json.loads(body)
        require(release.canonical(envelope)==body,"Noncanonical manifest")
        m = release.verify(envelope)
        require(m["version"]==version and m["commit"]==commit and m["sequence"]==sequence
                and m["artifacts"]==hashes and release.compatible(m) and not m["paused"]
                and version not in m["revoked"],"Wrong release")
        files = release.unpack(m,raw)
        with tempfile.TemporaryDirectory() as tmp:
            for name,data in files.items():
                target = Path(tmp)/name
                target.parent.mkdir(parents=True,exist_ok=True)
                target.write_bytes(data)
            (Path(tmp)/"manifest.json").write_bytes(body)
            subprocess.run([sys.executable,"-IB","main.py","--check-package"],cwd=tmp,check=True,timeout=60)
    print("Validated", version, commit, hashes["client.zip"])


if __name__ == "__main__":
    action, directory, version, commit, sequence = sys.argv[1:]
    require(action in {"build","verify"}, "Specify build or verify")
    check(Path(directory).resolve(),version,commit,int(sequence),action=="build")
