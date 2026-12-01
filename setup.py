"""Check the browser application when building a distributable wheel."""
from pathlib import Path
import runpy

from setuptools import setup
from setuptools.command.build_py import build_py

validate_frontend = runpy.run_path(str(Path(__file__).resolve().parent / "tools" / "build_portable.py"))["validate_frontend"]


def check_frontend(directory):
    validate_frontend({path.relative_to(directory).as_posix(): path.read_bytes()
                       for path in directory.rglob("*") if path.is_file()})


class BuildPy(build_py):
    def run(self):
        # Editable development installs may precede the frontend build.
        if not self.editable_mode:
            check_frontend(Path(self.get_package_dir("yuecang")) / "web" / "dist")
        super().run()
        if not self.editable_mode:
            check_frontend(Path(self.build_lib) / "yuecang" / "web" / "dist")


setup(cmdclass={"build_py": BuildPy})
