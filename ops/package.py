"""Build the compatible Telegram archive and the self-hosted package from one clean checkout."""

import argparse
import hashlib
import io
import re
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True
from src import release  # noqa: E402
from soxy_store import __version__  # noqa: E402

BASE = f"https://github.com/ProxySoxy/proxy-soxy-store/blob/v{release.VERSION}/"
DOCS = ("API", "EMBED", "CUSTOMIZE", "MIGRATION")
MODULES = ("__init__", "__main__", "client", "provider", "server", "store", "transport")
EXAMPLES = ("catalog", "checkout", "sdk_order", "telegram_bot", "wallet", "website")
LOCAL = {
    "LICENSE",
    "pyproject.toml",
    "examples/http.sh",
    "docs/widget.png",
    "soxy_store/openapi.yaml",
    *(f"docs/{name}{lang}.md" for name in DOCS for lang in ("", ".ru")),
    *(f"soxy_store/{name}.py" for name in MODULES),
    *(f"examples/{name}.py" for name in EXAMPLES),
    *(f"soxy_store/static/{name}" for name in ("shop.js", "shop.css", "shop.html", "embed.js")),
}


def read(name):
    path = ROOT / name
    if not path.is_file() or path.resolve() != path:
        raise ValueError(f"Invalid source {name}")
    return path.read_bytes()


def standalone():
    # Keep the original file set and canonical flat ZIP accepted by old clients.
    files = {f: read(f) for f in release.FILES}
    for lang in ("", ".ru"):
        page = read(f"docs/STANDALONE{lang}.md").decode()
        for code in ("", ".ru"):
            page = page.replace(f"(STANDALONE{code}.md)", f"(README{code}.md)")
            for name in ("EMBED", "API"):
                file = name + code + ".md"
                page = page.replace(f"({file})", f"({BASE}docs/{file})")
        page = page.replace("screens/", "docs/screens/").replace("(HOSTING.md", "(docs/HOSTING.md")
        page = page.replace("(../LICENSE)", "(LICENSE)").replace("(../.env.example)", "(.env.example)")
        files[f"README{lang}.md"] = page.encode()
    files["README.en.md"] = files["README.md"]
    files["docs/HOSTING.md"] = files["docs/HOSTING.md"].replace(b"(STANDALONE", b"(../README")
    return release.package(files)


def embed():
    files = {f: read(f) for f in LOCAL}
    # Keep links to full-repository guides usable in a small standalone download.
    for name in sorted(files):
        if name.endswith(".md"):
            doc = files[name].decode()

            def link(match):
                target = match.group(1)
                if target.startswith(("http", "#")):
                    return match.group()
                path = (Path(name).parent / target.split("#")[0]).as_posix()
                path = path.removeprefix("docs/../")
                if (
                    path in files
                    or path.startswith("README")
                    or any(k.startswith(path + "/") for k in files)
                ):
                    return match.group()
                return "](" + BASE + path + ("#" + target.split("#")[1] if "#" in target else "") + ")"

            files[name] = re.sub(r"\]\(([^)]+)\)", link, doc).encode()
    for lang in ("", ".ru"):
        page = (
            files["docs/EMBED" + lang + ".md"].decode().replace('src="widget.png"', 'src="docs/widget.png"')
        )

        def adjust(match):
            target = match.group(1)
            if target.startswith(("http", "#")):
                return match.group()
            return "](" + (target[3:] if target.startswith("../") else "docs/" + target) + ")"

        files["README" + lang + ".md"] = re.sub(r"\]\(([^)]+)\)", adjust, page).encode()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, body in sorted(files.items()):
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(info, body, compress_type=zipfile.ZIP_DEFLATED)
    return buf.getvalue()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    directory = parser.parse_args().out.absolute()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if any(directory.iterdir()) or release.VERSION != __version__:
        raise ValueError("Use an empty output directory and matching versions")
    (directory / "client.zip").write_bytes(standalone())
    (directory / "embed.zip").write_bytes(embed())
    (directory / "openapi.yaml").write_bytes(read("soxy_store/openapi.yaml"))
    subprocess.run(
        [sys.executable, "-m", "build", "--no-isolation", "--wheel", "--outdir", str(directory)],
        cwd=ROOT,
        check=True,
    )
    wheel = directory / f"proxy_soxy_embed-{__version__}-py3-none-any.whl"
    with zipfile.ZipFile(wheel) as archive:
        paths = {p for p in LOCAL if p.startswith("soxy_store/")}
        if paths != {p for p in archive.namelist() if ".dist-info/" not in p}:
            raise ValueError("Unexpected wheel contents")
        for p in paths:
            if read(p) != archive.read(p):
                raise ValueError("Wheel does not match current source")
    sums = {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest() + "  " + p.name + "\n"
        for p in sorted(directory.iterdir())
    }
    (directory / "SHA256SUMS").write_text(sums["client.zip"])
    (directory / "SHA256SUMS.all").write_text("".join(sums.values()))


if __name__ == "__main__":
    main()
