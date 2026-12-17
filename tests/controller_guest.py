"""Run the Python agent on RV64 Linux itself and exercise the upstream offline test adapter.

The actual Zhiyuan tool runs inside an ephemeral Linux system with no device passthrough,
no networking and no host disk. The upstream 'fake' runner is only a test of controller flow.
No output from the fixture is published outside this disposable VM.
"""

import argparse
import gzip
import stat
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rvperf.guest import Cpio, guest
from rvperf.sources import ZH
from tools.prepare_qemu import build, packages

FW = Path(".upstream") / ZH / "Zhiyuan_RV_ISA_Testing"
SCRIPT = r"""set -eu
cd /app
export PYTHONUTF8=1 LC_ALL=C
[ -e /dev/fd ] || ln -s /proc/self/fd /dev/fd
[ -e /dev/stdin ] || ln -s /proc/self/fd/0 /dev/stdin
[ -e /dev/stdout ] || ln -s /proc/self/fd/1 /dev/stdout
[ -e /dev/stderr ] || ln -s /proc/self/fd/2 /dev/stderr
uname -m
python3 -V
bash --version | head -1
python3 -m unittest discover -q
bash fw/tools/isa-test.d/tests/test-report.sh
bash fw/tools/isa-test.d/tests/test-isa-test.sh
python3 -m rvperf run --local --profile quick --framework fw --site demo || {
  cat .runs/*/raw/*/*.err
  exit 1
}
python3 - <<'PY'
from pathlib import Path
from rvperf.artifacts import verify
from rvperf.common import read_json
p=next(Path("demo/runs").iterdir())
verify(p, public=True)
d=read_json(p/"report.json")["devices"][0]
assert d["transport"]=="local" and d["kind"]=="qemu" and not d["errors"],d["errors"]
assert d["isa"]["status"]=="NOT_RUN"
for row in d["tests"]:
    if row["id"] in {"rv64i","gc","traps","architecture","cpu","memory","system","stress","abi"}:
        assert row["status"]=="PASS",row
print("Local agent on RV64 confirmed")
PY

# Apply a private registry to a disposable COPY. Never change the vendor platform registry.
cd fw
mkdir -p source/rv64i/I
printf 'offline fixture, never executed\n' > source/rv64i/I/I-add-00.elf
printf 'fake\tOffline fixture\tFAKE\ttools/isa-test.d/tests\tfake.env\n' >tools/isa-test.d/platforms.tsv
printf 'fake\tdemo\tOffline fixture\t-\tsource\tprepared/elfs\tprepared/elf-manifest.tsv\tmap.tsv\tna.tsv\t-\t@snapshot\n' >tools/isa-test.d/groups.tsv
printf 'add\trv64i/I/I-add-00.elf\n' >map.tsv
printf 'extra\tNot supported in fixture\n' >na.tsv
printf 'FAKE_GDB_TIMEOUT_SEC=8\nFAKE_GDB_RETRIES=4\n' >fake.env
cd ..
cat > inventory.json <<'JSON'
{"devices":[{"id":"TEST","platform":"fake","transport":"none",
 "isa":{"mode":"offline","group":"demo","prepare":true,"instructions":["add"],"per_test":7,"hart":2}}]}
JSON
python3 -m rvperf run --config inventory.json --framework fw --runs cache --site result || {
  cat cache/*/raw/*/*.err cache/*/raw/*/*.out
  exit 1
}
python3 - <<'PY'
from pathlib import Path
from rvperf.artifacts import verify
from rvperf.common import read_json
from rvperf.zhiyuan import Framework
p=next(Path("result/runs").iterdir())
verify(p, public=True)
root=Path("cache")/p.name
verify(root)
r=read_json(p/"report.json")["devices"][0]
assert r["status"]=="NOT_RUN" and r["isa"]["verified"] and r["isa"]["selected"]==1
native=root/"raw/TEST/native"
assert "offline=1" in (native/"fake-runner.txt").read_text()
reloaded=Framework(Path("fw")).evidence("fake","demo",native,Path("reimported"))
assert reloaded==r["isa"],reloaded
print("Verified native offline selection, receipt, checksum and re-import")
PY
"""


def app_layer(filename):
    with gzip.open(filename, "wb", compresslevel=2) as stream:
        cpio = Cpio(stream)
        seen = set()

        def include(src, rel):
            for parent in reversed(rel.parents):
                name = parent.as_posix()
                if name != "." and name not in seen:
                    seen.add(name)
                    cpio.add(name, mode=stat.S_IFDIR | 0o755)
            mode = 0o755 if rel.name == "isa-test" or rel.suffix == ".sh" else 0o644
            cpio.add(rel.as_posix(), src.read_bytes().replace(b"\r\n", b"\n"), stat.S_IFREG | mode)

        for pattern in ("rvperf/*.py", "rvperf/assets/*", "rvperf/payload/*", "tests/test_*.py",
                        "tests/__init__.py", "examples/*.json"):
            for src in Path(".").glob(pattern):
                if src.is_file() and not src.name.endswith(".local.json"):
                    include(src, Path("app") / src)
        for pattern in ("tools/isa-test", "tools/isa-test.d/**/*", "test-groups/rv64i-I/*.tsv",
                        "tools/k1/*.sh", "tools/k3/*.sh", "tools/dp1000/*.sh"):
            for src in FW.glob(pattern):
                if src.is_file():
                    include(src, Path("app/fw") / src.relative_to(FW))
        cpio.close()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--guest", type=Path, default=Path(".work/rvemu"))
    p.add_argument("--download", action="store_true")
    args = p.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        tmp = Path(directory)
        build(tmp, list(packages(args.guest, args.download, "alpine-controller.sha256")),
              overlay="controller.cpio.gz")
        app_layer(tmp / "app.cpio.gz")
        result = guest(args.guest, SCRIPT, 600, addons=False,
                       overlays=(tmp / "controller.cpio.gz", tmp / "app.cpio.gz"))
        print(result.out)
        if result.code:
            print(result.err[-800:], file=sys.stderr)
            sys.exit(result.code)
        if "Verified native offline selection" not in result.out:
            sys.exit("offline test did not finish")


if __name__ == "__main__":
    main()
