"""Smoke-test an installed Quisk wheel: load its compiled modules.

Loads the .pyd files directly, so neither wxPython nor a radio is needed (the
quisk package's __init__ imports the GUI).  soapy.pyd needs SoapySDR.dll from a
separate SoapySDR install, as with the official wheels, so it is only checked
for presence.
"""

import importlib.machinery
import importlib.util
import os
import sys

spec = importlib.util.find_spec("quisk")
if spec is None or not spec.submodule_search_locations:
    sys.exit("quisk is not installed")
pkg = list(spec.submodule_search_locations)[0]
print("Python", sys.version.split()[0], "quisk at", pkg)


def load(name, relpath):
    path = os.path.join(pkg, relpath)
    loader = importlib.machinery.ExtensionFileLoader(name, path)
    mod_spec = importlib.util.spec_from_file_location(name, path, loader=loader)
    module = importlib.util.module_from_spec(mod_spec)
    loader.exec_module(module)
    sys.modules[name] = module
    print("loaded", relpath)
    return module


os.add_dll_directory(pkg)  # libfftw3-3.dll and friends live beside _quisk.pyd
quisk_mod = load("_quisk", "_quisk.pyd")
assert hasattr(quisk_mod, "get_state"), "_quisk is missing get_state"
load("afedrinet_io", os.path.join("afedrinet", "afedrinet_io.pyd"))

for relpath in ("libfftw3-3.dll", "libwdsp.dll", os.path.join("soapypkg", "soapy.pyd")):
    if not os.path.isfile(os.path.join(pkg, relpath)):
        sys.exit("missing from wheel: " + relpath)
    print("present", relpath)

print("OK")
