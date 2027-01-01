#!/bin/sh
# Reproduce Plotroom PR 483 on Apple Silicon with uv and macOS sandbox-exec.
set -eu
cd "$(dirname "$0")"
test -x /usr/bin/sandbox-exec && command -v uv >/dev/null || { echo 'Requires macOS sandbox-exec and uv'; exit 1; }
root=$(mktemp -d /private/tmp/audit-plotroom.XXXXXXXX)
trap 'rm -rf "$root"' EXIT
cp replay.py deny.sb "$root/"
cd "$root"
export UV_PYTHON_INSTALL_DIR="$root/py" UV_CACHE_DIR="$root/cache" UV_NO_CONFIG=1
checkout() {
  mkdir "$1"
  curl -fsSL --max-time 90 "https://codeload.github.com/mgd43b/plotroom/tar.gz/$2" -o "$1.tar.gz"
  echo "$3  $1.tar.gz" | shasum -a 256 -c -
  tar -xzf "$1.tar.gz" --strip-components=1 -C "$1"
}
checkout base e2477dfc5a7039932123298c4bba223513aee326 bb14702917c798b852b9e7f26bd36344d334a04c2cbeb61223dd94930011bc8f
checkout fixed 5d9550c1f31d1959f680a4916b558c877658a45b cfe21149b6625a511d3a966f1fbce837a85eb0c4d6e1fba20468ee0726aa8871
cmp base/uv.lock fixed/uv.lock
uv venv --python 3.14.4 --managed-python env
env/bin/python -I - <<'PY' > mac.txt
import tomllib
with open("base/uv.lock","rb") as f:
    packages = tomllib.load(f)["package"]
for p in packages:
    if "registry" not in p["source"] or p["name"] in {
        "pywin32","httpx2-jsfetch","ruff","pyright","nodeenv","pytest-xdist"
    }:
        continue
    print(p["name"] + "==" + p["version"], *["--hash=" + w["hash"] for w in p["wheels"]])
PY
uv pip install -q --require-hashes --only-binary=:all: --python env/bin/python -r mac.txt
run_case() (
  label=$1 source=$2 tests=$3 node=$4 expected=$5
  shift 5
  scratch=$(mktemp -d "$root/run.XXXXXXXX")
  cd "$root/$tests"
  status=0
  env -i PATH=/usr/bin:/bin LANG=en_US.UTF-8 HOME="$scratch" TMPDIR="$scratch" \
    PYTHONPATH="$root:$root/$source/src" PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 \
    /usr/bin/sandbox-exec -D ROOT="$root" -D PYDIR="$root/py" -D SCRATCH="$scratch" -f "$root/deny.sb" \
    "$root/env/bin/python" -B -m pytest -p pytest_asyncio.plugin -p no:cacheprovider -qs --tb=short \
    "$@" "tests/test_merge_audit_and_commit_reads.py::$node" > "$scratch/result.log" 2>&1 || status=$?
  echo "---- $label"
  cat "$scratch/result.log"
  if [ "$status" != "$expected" ]; then echo 'Unexpected pytest exit status'; exit 1; fi
  case "$label" in
    original|control) grep -q '^1 passed in' "$scratch/result.log" ;;
    omit) grep -Fq "assert [] == ['passed']" "$scratch/result.log"
          grep -q '^1 failed in' "$scratch/result.log" ;;
    before) grep -q '^2 failed in' "$scratch/result.log"
            grep -Fq 'assert (None, None)' "$scratch/result.log" ;;
    after) grep -q '^2 passed in' "$scratch/result.log" ;;
  esac
)
old=test_a_merge_webhook_read_judges_the_merge_without_waiting_for_the_poll
regression=test_a_merge_webhook_judges_the_merge_when_rest_sends_no_merge_commit
run_case original base base "$old" 0
run_case control base base "$old" 0 -p replay --replay control
run_case omit base base "$old" 1 -p replay --replay omit
run_case before base fixed "$regression" 1
run_case after fixed fixed "$regression" 0
echo "Confirmed expected pass, pass, fail, two failures, two passes."
