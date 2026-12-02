"""Check the browser application when building a distributable wheel."""
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit

from setuptools import setup
from setuptools.command.build_py import build_py


class FrontendReferences(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts = []
        self.styles = []

    def handle_starttag(self, tag, attributes):
        values = dict(attributes)
        if tag == "script" and values.get("src"):
            self.scripts.append(values["src"])
        if tag == "link" and "stylesheet" in values.get("rel", "").split() and values.get("href"):
            self.styles.append(values["href"])


def check_frontend(directory):
    """Require local scripts, styles and notices in the built frontend."""
    index = directory / "index.html"
    if not index.is_file():
        raise ValueError("built_frontend_missing: run npm ci and npm run build in frontend before packaging")
    references = FrontendReferences()
    references.feed(index.read_text(encoding="utf-8"))
    if not references.scripts:
        raise ValueError("built_frontend_missing: index.html has no built script")
    files = {path.relative_to(directory).as_posix() for path in directory.rglob("*") if path.is_file()}
    for reference in references.scripts + references.styles:
        url = urlsplit(reference)
        path = PurePosixPath(unquote(url.path).lstrip("/"))
        if url.scheme or url.netloc or ".." in path.parts or "\\" in str(path) or str(path) not in files:
            raise ValueError(f"frontend_asset_missing: {reference}")
    if any(not urlsplit(reference).path.endswith(".js") for reference in references.scripts):
        raise ValueError("built_frontend_missing: scripts must be compiled JavaScript")
    notices = directory / "THIRD-PARTY-NOTICES.txt"
    if not notices.is_file() or not notices.read_bytes().strip():
        raise ValueError("frontend_notices_missing: run npm run build in frontend before packaging")


class BuildPy(build_py):
    def run(self):
        # Editable development installs may precede the frontend build.
        if not self.editable_mode:
            check_frontend(Path(self.get_package_dir("yuecang")) / "web" / "dist")
        super().run()
        if not self.editable_mode:
            check_frontend(Path(self.build_lib) / "yuecang" / "web" / "dist")


setup(cmdclass={"build_py": BuildPy})
