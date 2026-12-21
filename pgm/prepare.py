"""Build a local DSH source-mode probe using only the file-tool dependencies."""
from pathlib import Path
import os
import subprocess
from zipfile import ZipFile

WORK = Path(".tmp/pgm-dsh")
DSH = WORK / "dsh"
# DSH llm/src/attribution.ts requires ../package.json relative to import.meta.url.
PROBE = DSH / "packages/llm/llm/lib/pgm-probe.mjs"
LOOP = PROBE.with_name("pgm-loop.mjs")
ARCHIVE = Path("artifacts/archive/DSH-5cbf6b8d.zip")
DEPS = ["esbuild@0.28.2", "sharp@0.35.5", "diff@9.0.0", "chokidar@5.0.0",
        "zod@4.6.6", "koffi@3.1.1"]


def build() -> None:
    with ZipFile(ARCHIVE) as archive:
        archive.extractall(DSH, [
            name for name in archive.namelist()
            if name in {"tsconfig.base.json", "LICENSE", "pnpm-lock.yaml", "package.json"}
            or (name.startswith(("packages/", "vendor/"))
                and ("/src/" in name or name.endswith("/package.json") or "/locale/" in name))
        ])
    npm = "npm.cmd" if os.name == "nt" else "npm"
    subprocess.run([npm, "install", "--prefix", str(WORK), "--ignore-scripts", "--no-fund",
                    "--no-audit", "--save-exact", "--cache", str(WORK / ".npm"),
                    "--registry=https://registry.npmjs.org", *DEPS], check=True)
    bundle()


def bundle():
    esbuild = WORK / "node_modules/.bin" / ("esbuild.cmd" if os.name == "nt" else "esbuild")
    for src, dest in (("dsh.ts", PROBE), ("loop.ts", LOOP)):
        subprocess.run([str(esbuild), str(Path(__file__).with_name(src)), "--bundle",
                        "--platform=node", "--format=esm", "--target=node22", "--packages=external",
                        f"--tsconfig={DSH / 'tsconfig.base.json'}", f"--outfile={dest}"], check=True)


if __name__ == "__main__":
    build()
