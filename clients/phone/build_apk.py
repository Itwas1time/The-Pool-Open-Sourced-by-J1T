"""Build the Pool's phone app without Gradle: aapt2, javac, d8, zipalign and apksigner, run in order.

    python build_apk.py --sdk <Android SDK> --jdk <JDK 17>

The SDK needs build-tools (any recent) and platforms/android-35. The result is build/the-pool-phone.apk,
signed with the debug key in ~/.android/debug.keystore (made on first use). Install it with
    adb install -r build/the-pool-phone.apk
(build.gradle builds the same sources with Gradle, if you prefer.)
"""
import argparse
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

PACKAGE = "dev.thepool.phone"
PLATFORM = "android-35"
MIN_SDK, TARGET_SDK = 21, 34
VERSION_CODE, VERSION_NAME = 14, "0.14"

HERE = Path(__file__).resolve().parent
SRC = HERE / "src" / "main"
OUT = HERE / "build"


def run(*cmd, env=None):
    print(">", " ".join(str(c) for c in cmd[:3]), "...", flush=True)
    result = subprocess.run([str(c) for c in cmd], env=env, capture_output=True, text=True)
    if result.returncode:
        sys.exit(f"{Path(str(cmd[0])).name} failed:\n{result.stdout}\n{result.stderr}")
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sdk", type=Path, default=os.environ.get("ANDROID_HOME"), help="Android SDK ($ANDROID_HOME)")
    ap.add_argument("--jdk", type=Path, default=os.environ.get("JAVA_HOME"), help="JDK 17 ($JAVA_HOME)")
    args = ap.parse_args()
    if not args.sdk or not args.jdk:
        ap.error("give --sdk and --jdk (or set ANDROID_HOME and JAVA_HOME)")
    exe, bat = (".exe", ".bat") if os.name == "nt" else ("", "")
    tools = sorted((args.sdk / "build-tools").iterdir())[-1]
    android_jar = args.sdk / "platforms" / PLATFORM / "android.jar"
    jdk_bin = args.jdk / "bin"
    env = {**os.environ, "JAVA_HOME": str(args.jdk), "PATH": str(jdk_bin) + os.pathsep + os.environ.get("PATH", "")}
    for needed in (android_jar, tools / f"aapt2{exe}", tools / f"d8{bat}", jdk_bin / f"javac{exe}"):
        if not needed.exists():
            sys.exit(f"missing {needed}")

    shutil.rmtree(OUT, ignore_errors=True)
    (OUT / "gen").mkdir(parents=True)
    # Gradle takes the package from build.gradle's namespace; aapt2 needs it in the manifest
    manifest = (SRC / "AndroidManifest.xml").read_text(encoding="utf-8")
    manifest = manifest.replace("<manifest ", f'<manifest package="{PACKAGE}" ', 1)
    (OUT / "AndroidManifest.xml").write_text(manifest, encoding="utf-8")

    run(tools / f"aapt2{exe}", "compile", "--dir", SRC / "res", "-o", OUT / "res.zip")
    run(tools / f"aapt2{exe}", "link", "-o", OUT / "base.apk", "-I", android_jar,
        "--manifest", OUT / "AndroidManifest.xml", "--java", OUT / "gen",
        "--min-sdk-version", MIN_SDK, "--target-sdk-version", TARGET_SDK,
        "--version-code", VERSION_CODE, "--version-name", VERSION_NAME, OUT / "res.zip")

    sources = sorted(map(str, (SRC / "java").rglob("*.java"))) + sorted(map(str, (OUT / "gen").rglob("*.java")))
    boot = os.pathsep.join([str(android_jar), str(tools / "core-lambda-stubs.jar")])  # lambdas need the stubs
    run(jdk_bin / f"javac{exe}", "-source", "8", "-target", "8", "-bootclasspath", boot,
        "-encoding", "UTF-8", "-Xlint:-options", "-d", OUT / "classes", *sources, env=env)
    with zipfile.ZipFile(OUT / "classes.jar", "w") as jar:
        for f in (OUT / "classes").rglob("*.class"):
            jar.write(f, f.relative_to(OUT / "classes").as_posix())
    (OUT / "dex").mkdir()
    run(tools / f"d8{bat}", "--release", "--min-api", MIN_SDK, "--lib", android_jar,
        "--output", OUT / "dex", OUT / "classes.jar", env=env)

    shutil.copy(OUT / "base.apk", OUT / "unaligned.apk")
    with zipfile.ZipFile(OUT / "unaligned.apk", "a", zipfile.ZIP_DEFLATED) as apk:
        apk.write(OUT / "dex" / "classes.dex", "classes.dex")
    run(tools / f"zipalign{exe}", "-p", "-f", "4", OUT / "unaligned.apk", OUT / "aligned.apk")

    keystore = Path.home() / ".android" / "debug.keystore"
    if not keystore.exists():
        keystore.parent.mkdir(parents=True, exist_ok=True)
        run(jdk_bin / f"keytool{exe}", "-genkeypair", "-keystore", keystore, "-alias", "androiddebugkey",
            "-storepass", "android", "-keypass", "android", "-keyalg", "RSA", "-keysize", "2048",
            "-validity", "10000", "-dname", "CN=Android Debug,O=Android,C=US", env=env)
    final = OUT / "the-pool-phone.apk"
    run(tools / f"apksigner{bat}", "sign", "--ks", keystore, "--ks-pass", "pass:android",
        "--key-pass", "pass:android", "--out", final, OUT / "aligned.apk", env=env)
    print(f"built {final} ({final.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
