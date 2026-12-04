"""Compile Quisk's C extension modules for Windows with MinGW-w64 GCC.

Quisk's C code uses C99 complex arithmetic, which Microsoft's compiler does not
support, so the extensions are built with GCC from MSYS2's UCRT64 environment
(the same toolchain family as the official Quisk wheels).

Run this with the Windows CPython the wheel is for, with UCRT64's gcc on PATH
(or pass --gcc):

    python winbuild/build_win.py
    python -m pip wheel . --no-deps --no-build-isolation -w dist

The modules use Python's stable ABI (Py_LIMITED_API 3.11), so one build works on
every Python from 3.11 up.  libgcc and winpthread are linked statically; the
only runtime DLLs are the ones already shipped in the repository
(libfftw3-3.dll and the libraries it and libwdsp.dll need).

Outputs, written in place so setup.py packages them:
    _quisk.pyd
    afedrinet/afedrinet_io.pyd
    soapypkg/soapy.pyd          (only if SoapySDR headers are found)
"""

import argparse
import os
import shutil
import subprocess
import sys
import sysconfig
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OBJDIR = os.path.join(ROOT, "build", "win")

# Keep in step with the source list in setup.py.
QUISK_SOURCES = [
    "quisk.c", "sound.c", "is_key_down.c", "microphone.c", "utility.c",
    "sound_alsa.c", "sound_pulseaudio.c", "sound_portaudio.c", "sound_directx.c", "sound_wasapi.c",
    "filter.c", "extdemod.c", "freedv.c", "quisk_wdsp.c", "ac2yd/remote.c",
    "tci.c", "base64.c", "handshake.c", "sha1.c", "utf8.c", "ws.c",
]
QUISK_LIBS = ["ws2_32", "iphlpapi", "dsound", "winmm", "avrt", "ole32", "uuid"]

AFEDRI_SOURCES = ["import_quisk_api.c", "is_key_down.c", "afedrinet/afedrinet_io.c"]
AFEDRI_LIBS = ["ws2_32"]

SOAPY_SOURCES = ["import_quisk_api.c", "soapypkg/soapy.c"]
# Windows SoapySDR installs (PothosSDR and others) name the library SoapySDR.dll;
# MSYS2 names it libSoapySDR.dll.  We link against SoapySDR.dll, like the official wheels.
SOAPY_DLL = "SoapySDR.dll"

CFLAGS = [
    "-O2", "-fwrapv", "-std=gnu11",
    "-DPy_LIMITED_API=0x030B0000",          # Py_buffer etc. are in the stable ABI from 3.11
    "-DQUISK_HAVE_DIRECTX", "-DQUISK_HAVE_WASAPI",
    "-Wno-unused-variable", "-Wno-unused-but-set-variable",
]
LDFLAGS = [
    "-shared", "-s",
    "-static-libgcc",
    "-Wl,--enable-auto-import",
]


def run(cmd):
    print(" ".join(cmd), flush=True)
    subprocess.run(cmd, check=True, cwd=ROOT)


def compile_all(gcc, sources, tag, includes):
    """Compile sources to objects under build/win/<tag>/ and return their paths."""
    outdir = os.path.join(OBJDIR, tag)
    jobs = []
    for src in sources:
        obj = os.path.join(outdir, os.path.splitext(src)[0].replace("/", "_") + ".o")
        jobs.append((src, obj))
    os.makedirs(outdir, exist_ok=True)

    def one(job):
        src, obj = job
        run([gcc, "-c", src, "-o", obj] + CFLAGS + ["-I" + d for d in includes])
        return obj

    with ThreadPoolExecutor(max_workers=os.cpu_count() or 2) as pool:
        return list(pool.map(one, jobs))


def link(gcc, objs, target, libs, extra_inputs=()):
    os.makedirs(os.path.dirname(os.path.join(ROOT, target)) or ROOT, exist_ok=True)
    python3_dll = os.path.join(sys.base_prefix, "python3.dll")
    cmd = [gcc, "-o", target] + objs + list(extra_inputs) + [python3_dll]
    cmd += LDFLAGS + ["-l" + lib for lib in libs]
    # winpthread statically, so the module does not need libwinpthread-1.dll from this toolchain
    cmd += ["-Wl,-Bstatic", "-lpthread", "-Wl,-Bdynamic"]
    run(cmd)


def soapy_import_lib(gcc, objs):
    """Make an import library for SoapySDR.dll covering the SoapySDR functions objs use."""
    bindir = os.path.dirname(os.path.abspath(shutil.which(gcc) or gcc))
    nm = os.path.join(bindir, "nm")
    dlltool = os.path.join(bindir, "dlltool")
    undefined = subprocess.run([nm, "-u"] + objs, capture_output=True, text=True, check=True).stdout
    symbols = set()
    for line in undefined.splitlines():
        name = line.split()[-1] if line.split() else ""
        name = name[len("__imp_"):] if name.startswith("__imp_") else name  # headers use dllimport
        if name.startswith("SoapySDR"):
            symbols.add(name)
    symbols = sorted(symbols)
    if not symbols:
        sys.exit("No SoapySDR symbols found in " + " ".join(objs))
    outdir = os.path.join(OBJDIR, "soapy")
    def_file = os.path.join(outdir, "SoapySDR.def")
    with open(def_file, "w") as fp:
        fp.write("LIBRARY %s\nEXPORTS\n" % SOAPY_DLL)
        fp.writelines("  %s\n" % sym for sym in symbols)
    lib = os.path.join(outdir, "libSoapySDR_dll.a")
    run([dlltool, "-d", def_file, "-l", lib])
    return lib


def find_header(gcc, header):
    """True if gcc can find the given header."""
    probe = subprocess.run([gcc, "-E", "-x", "c", "-"], input="#include <%s>\n" % header,
                           capture_output=True, text=True, cwd=ROOT)
    return probe.returncode == 0


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--gcc", default=shutil.which("gcc") or "gcc",
                        help="path to MSYS2 UCRT64 gcc (default: gcc on PATH)")
    parser.add_argument("--soapy", choices=["auto", "yes", "no"], default="auto",
                        help="build the SoapySDR module (default: if its headers are found)")
    args = parser.parse_args()

    if sys.platform != "win32":
        sys.exit("build_win.py builds the Windows modules; use the makefile elsewhere.")
    gcc = args.gcc
    py_include = sysconfig.get_paths()["include"]
    includes = [".", py_include]
    fftw_dll = os.path.join(ROOT, "libfftw3-3.dll")

    print("Python:", sys.version.split()[0], sys.base_prefix)
    run([gcc, "--version"])
    if not find_header(gcc, "fftw3.h"):
        sys.exit("fftw3.h not found: install mingw-w64-ucrt-x86_64-fftw in MSYS2.")

    objs = compile_all(gcc, QUISK_SOURCES, "quisk", includes)
    link(gcc, objs, "_quisk.pyd", QUISK_LIBS, extra_inputs=[fftw_dll])

    objs = compile_all(gcc, AFEDRI_SOURCES, "afedrinet", includes)
    link(gcc, objs, "afedrinet/afedrinet_io.pyd", AFEDRI_LIBS)

    want_soapy = args.soapy == "yes" or (args.soapy == "auto" and find_header(gcc, "SoapySDR/Device.h"))
    if want_soapy:
        objs = compile_all(gcc, SOAPY_SOURCES, "soapy", includes)
        link(gcc, objs, "soapypkg/soapy.pyd", [], extra_inputs=[soapy_import_lib(gcc, objs)])
    else:
        print("Skipping soapypkg/soapy.pyd: SoapySDR headers not found.")

    print("Done.")


if __name__ == "__main__":
    main()
