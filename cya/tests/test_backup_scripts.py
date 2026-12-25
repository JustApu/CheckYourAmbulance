"""deploy/backup scripts, run offline against stand-ins for MariaDB, GnuPG, rsync and rclone.

The real scripts run under bash with mariadb, mariadb-dump, mariadb-binlog, gpg and rsync replaced
on PATH by small scripts that record their arguments. "Encryption" is a copy, so the tests can
read what would have been uploaded. gzip, gunzip and flock are the real ones.
"""

import gzip
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

SCRIPTS = Path(settings.BASE_DIR) / "deploy" / "backup"
POSITION = "-- CHANGE MASTER TO MASTER_LOG_FILE='mariadb-bin.000004', MASTER_LOG_POS=344;\n"
SOURCE_ID = "0123456789abcdef0123456789abcdef"

STUBS = {
    "mariadb": r"""#!/bin/bash
printf '%s\0' "$@" > "$STUB_DIR/mariadb.$(date +%s%N)"
query=""
while [ $# -gt 0 ]; do
  case "$1" in -N) ;; -e) query=$2; shift ;; *) target=$1 ;; esac
  shift
done
case "$query" in
  "") cat > "$STUB_DIR/loaded.$target.$(date +%s%N)" ;;
  "FLUSH BINARY LOGS")
    echo flush >> "$STUB_DIR/flushes"
    # FLUSH_ADVANCES: each flush opens the next log, as the server does.
    [ -z "${FLUSH_ADVANCES:-}" ] || {
      n=$(cat "$STUB_DIR/current"); n=${n##*.}
      printf 'mariadb-bin.%06d\n' $((10#$n + 1)) > "$STUB_DIR/current"
      touch "$STUB_DIR/binlogs/$(cat "$STUB_DIR/current")"
    } ;;
  "SHOW MASTER STATUS") printf '%s\t120\n' "$(cat "$STUB_DIR/current")" ;;
  "SELECT @@log_bin_basename") echo "$STUB_DIR/binlogs/mariadb-bin" ;;
  "SHOW BINARY LOGS")
    [ -z "${SHOW_LOGS_FAIL:-}" ] || { echo "synthetic server gone" >&2; exit 1; }
    for f in $(ls "$STUB_DIR/binlogs" | sort); do printf '%s\t9\n' "$f"; done ;;
  SELECT\ 1\ FROM\ information_schema*) grep -q "'$(cat "$STUB_DIR/existing" 2>/dev/null)'" <<<"$query" && echo 1 ;;
  CREATE\ DATABASE*) echo "$query" >> "$STUB_DIR/created" ;;
  # cya-backup-full-all: the routing table's names (file routing) and the server's (schemata).
  "SELECT database_name, state, EXISTS"*)
    [ -z "${ROUTING_FAIL:-}" ] || { echo "synthetic routing failure" >&2; exit 1; }
    echo "$query" >> "$STUB_DIR/routing-queries"
    cat "$STUB_DIR/routing" 2>/dev/null ;;
  "SELECT SCHEMA_NAME FROM information_schema.SCHEMATA") cat "$STUB_DIR/schemata" 2>/dev/null ;;
  # cya-backup-full, under an agency's barrier: the databases whose drop has begun (file dropping).
  "SELECT database_name FROM "*)
    [ -z "${DROP_LIST_FAIL:-}" ] || { echo "synthetic routing failure" >&2; exit 1; }
    echo "$query" >> "$STUB_DIR/drop-queries"
    cat "$STUB_DIR/dropping" 2>/dev/null ;;
esac
exit 0
""",
    "mariadb-dump": r"""#!/bin/bash
printf '%s\0' "$@" > "$STUB_DIR/dump-args"
echo "${@: -1}" >> "$STUB_DIR/dumped"
[ -n "${DUMP_FAIL:-}" ] && { echo "synthetic dump failure" >&2; exit 2; }
# DUMP_FAIL_MATCH fails only the dump of that database.
[ "${DUMP_FAIL_MATCH:-}" = "${@: -1}" ] && { echo "synthetic dump failure" >&2; exit 2; }
[ -z "${DUMP_SLEEP:-}" ] || sleep "$DUMP_SLEEP"
printf '%s' "$DUMP_POSITION"
echo "CREATE TABLE synthetic (id int);"
""",
    "gpg": r"""#!/bin/bash
out=""; decrypt=""; file=""
while [ $# -gt 0 ]; do
  case "$1" in -o) out=$2; shift ;; --decrypt) decrypt=1 ;; --recipient) echo "$2" >> "$STUB_DIR/recipients"; shift ;;
    --homedir) shift ;; -*) ;; *) file=$1 ;; esac
  shift
done
if [ -n "$decrypt" ]; then
  cat "$file"
  [ -z "${GPG_FAIL_AFTER_OUTPUT:-}" ] || {
    echo "synthetic late decryption failure" >&2
    exit 13
  }
else
  cat > "$out"
fi
""",
    "rsync": r"""#!/bin/bash
args=("$@"); dest=${args[-1]}; src=${args[-2]}
echo "$src -> $dest" >> "$STUB_DIR/uploads"
[ -n "${RSYNC_FAIL:-}" ] && { echo "synthetic upload failure" >&2; exit 12; }
mkdir -p "$STUB_DIR/store"; cp "$src" "$STUB_DIR/store/"
""",
    # The remote backup:synthetic/agency is the directory remote-store; a path under it keeps its
    # prefix (daily/, monthly/, binlog/). RCLONE_UPLOAD_FAIL_MATCH fails only uploads whose
    # destination contains it; the file hidden-versions lists extra names a versions listing
    # shows; RCLONE_DELETE_FAIL_AFTER fails every delete call after that many have succeeded.
    # RCLONE_UPLOAD_BLOCK_MATCH holds an upload whose destination contains it: it creates
    # upload-blocked and waits (up to 60 s) for upload-release, before any failure it is given.
    # To act while the check runs: files in the directory arriving reach binlog/ just before a
    # versions listing, and files in binlog/ named in pruned-after-versions leave just after it.
    "rclone": r"""#!/bin/bash
args=("$@"); i=0
printf '%s\n' "$*" >> "$STUB_DIR/rclone-calls"
while [ "$i" -lt "${#args[@]}" ]; do
  case "${args[$i]}" in
    --config) i=$((i + 2)) ;;
    copyto|lsf|delete|listremotes) command=${args[$i]}; i=$((i + 1)); break ;;
    *) i=$((i + 1)) ;;
  esac
done
remaining=(); recursive=""; versions=""; files_from=""
while [ "$i" -lt "${#args[@]}" ]; do
  case "${args[$i]}" in
    --no-check-dest|--files-only|--no-traverse|--b2-hard-delete|--long) i=$((i + 1)) ;;
    --recursive) recursive=1; i=$((i + 1)) ;;
    --b2-versions|--s3-versions) versions=1; i=$((i + 1)) ;;
    --retries) i=$((i + 2)) ;;
    --files-from-raw) files_from=${args[$((i + 1))]}; i=$((i + 2)) ;;
    *) remaining+=("${args[$i]}"); i=$((i + 1)) ;;
  esac
done
local_path() {  # backup:synthetic/agency/<rel> -> remote-store/<rel>
  local rel=${1#*:}; rel=${rel#synthetic/agency}; rel=${rel#/}; rel=${rel%/}
  echo "$STUB_DIR/remote-store${rel:+/$rel}"
}
case "$command" in
  listremotes) echo "backup: ${RCLONE_REMOTE_TYPE:-s3}"; exit 0 ;;
  lsf)
    [ -z "${RCLONE_LIST_FAIL:-}" ] || { echo "synthetic list failure" >&2; exit 3; }
    dir=$(local_path "${remaining[0]}")
    if [ -n "$versions" ] && [ -d "$STUB_DIR/arriving" ]; then
      for path in "$STUB_DIR/arriving"/*; do [ ! -f "$path" ] || mv "$path" "$dir/"; done
    fi
    if [ -d "$dir" ]; then
      if [ -n "$recursive" ]; then
        (cd "$dir" && find . -type f | sed 's#^\./##' | sort)
      else
        for path in "$dir"/*; do [ -f "$path" ] && basename "$path"; done
      fi
    fi
    [ -z "$versions" ] || [ ! -f "$STUB_DIR/hidden-versions" ] || cat "$STUB_DIR/hidden-versions"
    [ -z "${RCLONE_LIST_EXTRA:-}" ] || printf '%s\n' "$RCLONE_LIST_EXTRA"
    if [ -n "$versions" ] && [ -f "$STUB_DIR/pruned-after-versions" ]; then
      mkdir -p "$STUB_DIR/pruned"
      while IFS= read -r name; do
        [ ! -f "$dir/$name" ] || mv "$dir/$name" "$STUB_DIR/pruned/"
      done < "$STUB_DIR/pruned-after-versions"
    fi
    exit 0
    ;;
  delete)
    calls=$(( $(cat "$STUB_DIR/delete-count" 2>/dev/null || echo 0) + 1 ))
    echo "$calls" > "$STUB_DIR/delete-count"
    if [ -n "${RCLONE_DELETE_FAIL_AFTER:-}" ] && [ "$calls" -gt "$RCLONE_DELETE_FAIL_AFTER" ]; then
      echo "synthetic delete failure" >&2; exit 6
    fi
    dir=$(local_path "${remaining[0]}")
    while IFS= read -r name; do
      echo "$name" >> "$STUB_DIR/deleted"
      rm -f "$dir/$name"
    done < "$files_from"
    exit 0
    ;;
esac
src=${remaining[0]} dest=${remaining[1]}
[ -z "${RCLONE_FAIL:-}" ] || [ -n "${RCLONE_FAIL_AFTER_WRITE:-}" ] || {
  echo "synthetic transfer failure" >&2; exit 4;
}
if [ -n "${RCLONE_UPLOAD_BLOCK_MATCH:-}" ] && [[ "$dest" == *"$RCLONE_UPLOAD_BLOCK_MATCH"* ]]; then
  touch "$STUB_DIR/upload-blocked"
  for _ in $(seq 600); do [ -e "$STUB_DIR/upload-release" ] && break; sleep 0.1; done
fi
if [ -n "${RCLONE_UPLOAD_FAIL_MATCH:-}" ] && [[ "$dest" == *"$RCLONE_UPLOAD_FAIL_MATCH"* ]]; then
  echo "synthetic transfer failure" >&2; exit 4
fi
mkdir -p "$STUB_DIR/remote-store"
if [[ "$src" == backup:* ]]; then
  cp "$(local_path "$src")" "$dest"
elif [[ "$dest" == backup:* ]]; then
  target=$(local_path "$dest"); mkdir -p "$(dirname "$target")"; cp "$src" "$target"
else
  echo "unexpected synthetic rclone path" >&2; exit 5
fi
[ -z "${RCLONE_FAIL_AFTER_WRITE:-}" ] || { echo "synthetic lost transfer response" >&2; exit 4; }
""",
    "mariadb-binlog": r"""#!/bin/bash
echo "TZ=$TZ" > "$STUB_DIR/binlog-env"
printf '%s\0' "$@" > "$STUB_DIR/binlog-args"
echo "-- synthetic replay"
""",
}


class BackupScriptCase(SimpleTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        bin_dir = self.dir / "bin"
        bin_dir.mkdir()
        for name, text in STUBS.items():
            (bin_dir / name).write_text(text)
            (bin_dir / name).chmod(0o700)
        self.conf = self.dir / "conf"
        self.conf.mkdir()
        (self.conf / "rclone.conf").write_text("synthetic config\n")
        (self.conf / "backup.conf").write_text(
            "ROUTING_DATABASE=cya_synthetic\nSTORE=backup@store.example.test:\nRECIPIENT=SYNTHETICKEY\n"
        )
        self.state = self.dir / "state"
        self.state.mkdir()
        (self.dir / "binlogs").mkdir()
        (self.dir / "current").write_text("mariadb-bin.000005\n")
        self.env = {
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "STUB_DIR": str(self.dir),
            "CYA_BACKUP_CONF": str(self.conf),
            "CYA_BACKUP_STATE": str(self.state),
            "CYA_RESTORE_TMP": str(self.dir),
            "DUMP_POSITION": POSITION,
        }

    @property
    def chain_state(self):
        config = (self.conf / "backup.conf").read_text()
        if "STORE_TYPE=rclone" in config:
            for line in config.splitlines():
                if line.startswith("BACKUP_SOURCE_ID="):
                    path = self.state / line.partition("=")[2]
                    path.mkdir(exist_ok=True)
                    return path
        return self.state

    def run_script(self, name, *args, **extra):
        env = {**self.env, **{key: str(value) for key, value in extra.items()}}
        return subprocess.run(
            ["bash", str(SCRIPTS / name), *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def lines(self, name):
        path = self.dir / name
        return path.read_text().splitlines() if path.exists() else []

    def args(self, name):
        return (self.dir / name).read_text().split("\0")[:-1]

    def binlog(self, name, text="binary log"):
        (self.dir / "binlogs" / name).write_text(text)


class FullBackupTests(BackupScriptCase):
    def test_a_full_backup_flushes_dumps_encrypts_and_uploads(self):
        result = self.run_script("cya-backup-full", "cya_synthetic")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.chain_state / "binlog-from").read_text(), "mariadb-bin.000005\n")
        dump = self.args("dump-args")
        for option in ("--single-transaction", "--master-data=2", "--routines", "--triggers"):
            self.assertIn(option, dump)
        self.assertEqual(dump[-1], "cya_synthetic")
        self.assertEqual(self.lines("recipients"), ["SYNTHETICKEY"])
        (uploaded,) = list((self.dir / "store").iterdir())
        self.assertRegex(
            uploaded.name,
            r"^full-cya_synthetic-\d{8}T\d{6}Z\.sql\.gz\.gpg$",
        )
        self.assertTrue(gzip.decompress(uploaded.read_bytes()).decode().startswith(POSITION))
        self.assertTrue(self.lines("uploads")[0].endswith(" -> backup@store.example.test:"))
        self.assertEqual([p.name for p in self.state.iterdir() if p.name.startswith("full.")], [])

    def test_a_failed_dump_or_upload_fails_the_backup(self):
        for failure in ({"DUMP_FAIL": 1}, {"RSYNC_FAIL": 1}):
            with self.subTest(failure=failure):
                shutil.rmtree(self.dir / "store", ignore_errors=True)
                result = self.run_script("cya-backup-full", "cya_synthetic", **failure)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse((self.dir / "store").exists())

    def test_a_failed_backup_keeps_the_previous_shipping_start(self):
        # The last good backup started at 000003; 000004 is closed but not shipped yet.
        self.state.mkdir(exist_ok=True)
        (self.chain_state / "binlog-from").write_text("mariadb-bin.000003\n")
        for name in ("mariadb-bin.000003", "mariadb-bin.000004", "mariadb-bin.000005"):
            self.binlog(name, f"log {name}")
        (self.chain_state / "shipped").write_text("mariadb-bin.000003\n")
        for failure in ({"DUMP_FAIL": 1}, {"RSYNC_FAIL": 1}):
            with self.subTest(failure=failure):
                result = self.run_script("cya-backup-full", "cya_synthetic", **failure)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(
                    (self.chain_state / "binlog-from").read_text(), "mariadb-bin.000003\n"
                )
                self.assertFalse((self.chain_state / "binlog-from.new").exists())
        # Shipping still continues the previous backup's chain: 000004 goes out.
        (self.dir / "current").write_text("mariadb-bin.000006\n")
        shipped = self.run_script("cya-backup-binlog")
        self.assertEqual(shipped.returncode, 0, shipped.stderr)
        self.assertEqual(
            self.lines("state/shipped"),
            ["mariadb-bin.000003", "mariadb-bin.000004", "mariadb-bin.000005"],
        )
        # A successful backup then moves the start.
        self.assertEqual(self.run_script("cya-backup-full", "cya_synthetic").returncode, 0)
        self.assertEqual((self.chain_state / "binlog-from").read_text(), "mariadb-bin.000006\n")

    def test_a_missing_setting_stops_before_anything_runs(self):
        (self.conf / "backup.conf").write_text("ROUTING_DATABASE=cya_synthetic\n")
        result = self.run_script("cya-backup-full", "cya_synthetic")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.dir / "dump-args").exists())

    def test_invalid_source_id_stops_before_dumping(self):
        (self.conf / "backup.conf").write_text(
            "ROUTING_DATABASE=cya_synthetic\nSTORE_TYPE=rclone\nBACKUP_SOURCE_ID=not-a-source-id\n"
            "STORE=backup:synthetic/agency\n"
            f"RCLONE_CONFIG={self.conf / 'rclone.conf'}\nRECIPIENT=SYNTHETICKEY\n"
        )
        result = self.run_script("cya-backup-full", "cya_synthetic")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("BACKUP_SOURCE_ID must be 32 lowercase hexadecimal characters", result.stderr)
        self.assertFalse((self.dir / "dump-args").exists())

    def test_rclone_upload_uses_unique_object_name_and_advances_state_on_success(self):
        (self.conf / "backup.conf").write_text(
            "ROUTING_DATABASE=cya_synthetic\nBACKUP_SOURCE_ID=0123456789abcdef0123456789abcdef\n"
            "STORE_TYPE=rclone\nSTORE=backup:synthetic/agency\n"
            f"RCLONE_CONFIG={self.conf / 'rclone.conf'}\nRECIPIENT=SYNTHETICKEY\n"
        )
        result = self.run_script("cya-backup-full", "cya_synthetic")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.chain_state / "binlog-from").read_text(), "mariadb-bin.000005\n")
        (uploaded,) = [
            path
            for path in (self.dir / "remote-store" / "daily").iterdir()
            if path.name.endswith(".sql.gz.gpg")  # not the start marker (#370)
        ]
        self.assertRegex(
            uploaded.name,
            (
                r"^full-cya_synthetic-0123456789abcdef0123456789abcdef-"
                r"\d{8}T\d{15}Z-[0-9a-f-]{36}\.sql\.gz\.gpg$"
            ),
        )
        self.assertIn("--no-check-dest --retries 1", self.lines("rclone-calls")[0])
        self.assertTrue(gzip.decompress(uploaded.read_bytes()).decode().startswith(POSITION))

    def test_rclone_failure_does_not_advance_full_backup_marker(self):
        (self.conf / "backup.conf").write_text(
            "ROUTING_DATABASE=cya_synthetic\nBACKUP_SOURCE_ID=0123456789abcdef0123456789abcdef\n"
            "STORE_TYPE=rclone\nSTORE=backup:synthetic/agency\n"
            f"RCLONE_CONFIG={self.conf / 'rclone.conf'}\nRECIPIENT=SYNTHETICKEY\n"
        )
        (self.chain_state / "binlog-from").write_text("mariadb-bin.000003\n")
        result = self.run_script("cya-backup-full", "cya_synthetic", RCLONE_FAIL=1)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.chain_state / "binlog-from").read_text(), "mariadb-bin.000003\n")
        self.assertFalse((self.chain_state / "binlog-from.new").exists())

    def test_rclone_configuration_error_stops_before_dump(self):
        (self.conf / "backup.conf").write_text(
            "ROUTING_DATABASE=cya_synthetic\nBACKUP_SOURCE_ID=0123456789abcdef0123456789abcdef\n"
            "STORE_TYPE=rclone\nSTORE=backup:synthetic/agency\n"
            "RECIPIENT=SYNTHETICKEY\n"
        )
        result = self.run_script("cya-backup-full", "cya_synthetic")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.dir / "dump-args").exists())


class BinlogShippingTests(BackupScriptCase):
    def test_new_source_id_does_not_reuse_another_historys_local_state(self):
        next_source_id = "abcdefabcdefabcdefabcdefabcdefab"
        previous = self.state / SOURCE_ID
        previous.mkdir()
        (previous / "binlog-from").write_text("mariadb-bin.000004\n")
        (previous / "shipped").write_text(f"{SOURCE_ID}:mariadb-bin.000004\n")
        (self.conf / "backup.conf").write_text(
            f"ROUTING_DATABASE=cya_synthetic\nBACKUP_SOURCE_ID={next_source_id}\n"
            "STORE_TYPE=rclone\nSTORE=backup:synthetic/agency\n"
            f"RCLONE_CONFIG={self.conf / 'rclone.conf'}\nRECIPIENT=SYNTHETICKEY\n"
        )
        result = self.run_script("cya-backup-binlog")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no full backup yet for this source ID", result.stderr)
        self.assertEqual(self.lines("uploads"), [])

    def test_closed_logs_from_the_full_backup_are_shipped_once(self):
        for name in ("mariadb-bin.000003", "mariadb-bin.000004", "mariadb-bin.000005"):
            self.binlog(name, f"log {name}")
        self.state.mkdir(exist_ok=True)
        (self.chain_state / "binlog-from").write_text("mariadb-bin.000004\n")
        result = self.run_script("cya-backup-binlog")
        self.assertEqual(result.returncode, 0, result.stderr)
        # 000003 predates the full backup; 000005 is still being written.
        self.assertEqual(self.lines("state/shipped"), ["mariadb-bin.000004"])
        (uploaded,) = list((self.dir / "store").iterdir())
        self.assertEqual(
            uploaded.name,
            "binlog-mariadb-bin.000004.gz.gpg",
        )
        self.assertEqual(gzip.decompress(uploaded.read_bytes()).decode(), "log mariadb-bin.000004")
        self.assertEqual(self.lines("flushes"), ["flush"])
        again = self.run_script("cya-backup-binlog")
        self.assertIn("shipped=0", again.stdout)
        self.assertEqual(len(self.lines("uploads")), 1)

    def test_a_failed_upload_is_retried_next_time(self):
        self.binlog("mariadb-bin.000004")
        self.state.mkdir(exist_ok=True)
        (self.chain_state / "binlog-from").write_text("mariadb-bin.000004\n")
        failed = self.run_script("cya-backup-binlog", RSYNC_FAIL=1)
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual(self.lines("state/shipped"), [])
        retried = self.run_script("cya-backup-binlog")
        self.assertEqual(retried.returncode, 0, retried.stderr)
        self.assertEqual(self.lines("state/shipped"), ["mariadb-bin.000004"])

    def test_rclone_binlog_attempts_are_unique_and_failure_does_not_mark_shipped(self):
        self.binlog("mariadb-bin.000004")
        (self.conf / "backup.conf").write_text(
            "ROUTING_DATABASE=cya_synthetic\nBACKUP_SOURCE_ID=0123456789abcdef0123456789abcdef\n"
            "STORE_TYPE=rclone\nSTORE=backup:synthetic/agency\n"
            f"RCLONE_CONFIG={self.conf / 'rclone.conf'}\nRECIPIENT=SYNTHETICKEY\n"
        )
        (self.chain_state / "binlog-from").write_text("mariadb-bin.000004\n")
        failed = self.run_script("cya-backup-binlog", RCLONE_FAIL=1, RCLONE_FAIL_AFTER_WRITE=1)
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual(self.lines(f"state/{SOURCE_ID}/shipped"), [])
        (first_attempt,) = list((self.dir / "remote-store" / "binlog").iterdir())
        retried = self.run_script("cya-backup-binlog")
        self.assertEqual(retried.returncode, 0, retried.stderr)
        self.assertEqual(
            self.lines(f"state/{SOURCE_ID}/shipped"), [f"{SOURCE_ID}:mariadb-bin.000004"]
        )
        attempts = list((self.dir / "remote-store" / "binlog").iterdir())
        self.assertEqual(len(attempts), 2)  # uncertain first response did not overwrite its object
        self.assertNotEqual(attempts[0].name, attempts[1].name)
        uploaded = next(path for path in attempts if path != first_attempt)
        self.assertRegex(
            uploaded.name,
            (
                r"^binlog-0123456789abcdef0123456789abcdef-mariadb-bin\.000004--"
                r"\d{8}T\d{15}Z-[0-9a-f-]{36}\.gz\.gpg$"
            ),
        )
        self.assertEqual(len(self.lines("rclone-calls")), 2)

    def test_no_full_backup_yet_ships_nothing(self):
        self.state.mkdir(exist_ok=True)
        result = self.run_script("cya-backup-binlog")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no full backup yet", result.stderr)
        self.assertEqual(self.lines("uploads"), [])


class RestoreTests(BackupScriptCase):
    STOP = "2026-06-01 12:00:00"

    def store(self, *binlogs, position=POSITION, name="offsite"):
        store = self.dir / name
        store.mkdir()
        dump = position + "CREATE TABLE synthetic (id int);\n"
        (store / "full-cya_synthetic-20260601T020000Z.sql.gz.gpg").write_bytes(
            gzip.compress(dump.encode())
        )
        for name in binlogs:
            (store / f"binlog-{name}.gz.gpg").write_bytes(gzip.compress(f"log {name}".encode()))
        return store

    def restore(self, store, *args):
        args = args or ("cya_synthetic", "cya_restored", self.STOP)
        return self.run_script("cya-restore", str(store), str(self.dir / "gnupg"), *args)

    def remote_object(self, name, content):
        remote = self.dir / "remote-store"
        remote.mkdir(exist_ok=True)
        (remote / name).write_bytes(gzip.compress(content.encode()))

    def remote_restore(self, *args, **extra):
        args = args or ("cya_synthetic", "cya_restored", self.STOP)
        return self.run_script(
            "cya-restore",
            "backup:synthetic/agency",
            str(self.dir / "gnupg"),
            *args,
            str(self.conf / "rclone.conf"),
            **extra,
        )

    # A host's store holds every database's fulls; the logs are the host's, shared (#370 Part 2).
    AGENCY_A = "cyaa" + "a" * 32
    AGENCY_B = "cyaa" + "b" * 32
    FULLS = [  # (database, stamp, dump log, marker table)
        ("cya_synthetic", "20260601T020000", "mariadb-bin.000004", "routing_dump"),
        ("cyaa" + "a" * 32, "20260601T020100", "mariadb-bin.000005", "a_dump"),
        ("cyaa" + "b" * 32, "20260601T020200", "mariadb-bin.000006", "b_dump"),
        ("cyaa" + "b" * 32, "20260601T110000", "mariadb-bin.000007", "b_newer_dump"),
        ("cyaa" + "a" * 32, "20260601T130000", "mariadb-bin.000008", "a_after_stop_dump"),
        ("cya_synthetic_old", "20260601T115900", "mariadb-bin.000008", "other_routing_dump"),
    ]

    def interleaved(self, remote=False):
        """Every database's fulls in one listing, the host's logs 000004 to 000008, and a
        retired source's log 000009 (never replayed)."""
        other_source = "c" * 32
        objects = {}
        for number, (database, moment, log, table) in enumerate(self.FULLS, 1):
            name = (
                f"full-{database}-{SOURCE_ID}-{moment}000000000Z-"
                f"00000000-0000-4000-8000-{number:012d}.sql.gz.gpg"
            )
            dump = (
                f"-- CHANGE MASTER TO MASTER_LOG_FILE='{log}', MASTER_LOG_POS=344;\n"
                f"CREATE TABLE {table} (id int);\n"
            )
            objects[("daily/" if remote else "") + name] = dump
        for number in range(4, 9):
            log = f"mariadb-bin.{number:06d}"
            objects[("binlog/" if remote else "") + f"binlog-{SOURCE_ID}-{log}.gz.gpg"] = (
                f"log {log}"
            )
        objects[
            ("binlog/" if remote else "") + f"binlog-{other_source}-mariadb-bin.000009.gz.gpg"
        ] = "a retired source's log"
        root = self.dir / ("remote-store" if remote else "interleaved")
        for key, content in objects.items():
            path = root / key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(gzip.compress(content.encode()))
        return root

    def assert_restored(self, result, table, log, replayed, source):
        self.assertEqual(result.returncode, 0, result.stderr)
        (load, _replay) = sorted(
            p for p in self.dir.iterdir() if p.name.startswith("loaded.cya_restored")
        )
        dump = load.read_text()
        self.assertIn(f"CREATE TABLE {table} ", dump)
        for _, _, _, other in self.FULLS:
            if other != table:
                self.assertNotIn(f"CREATE TABLE {other} ", dump)
        self.assertIn(f"position={log}:344", result.stdout)
        args = self.args("binlog-args")
        self.assertIn(f"--database={source}", args)  # only the source's events are kept,
        self.assertIn(f"--rewrite-db={source}->cya_restored", args)  # then renamed
        self.assertNotIn(
            f"--database={self.AGENCY_B if source != self.AGENCY_B else self.AGENCY_A}", args
        )
        self.assertIn("--start-position=344", args)
        self.assertEqual([Path(p).name for p in args if not p.startswith("--")], replayed)
        self.assertEqual(list(self.dir.glob("cya-restore.*")), [])

    def test_one_agency_is_restored_from_its_own_full_among_every_databases(self):
        store = self.interleaved()
        result = self.restore(store, self.AGENCY_A, "cya_restored", self.STOP)
        self.assert_restored(
            result,
            "a_dump",  # not B's newer full, nor A's full after the stop
            "mariadb-bin.000005",
            [
                "mariadb-bin.000005",
                "mariadb-bin.000006",
                "mariadb-bin.000007",
                "mariadb-bin.000008",
            ],
            self.AGENCY_A,
        )

    def test_each_database_restores_from_its_own_newest_full(self):
        cases = {
            self.AGENCY_B: ("b_newer_dump", "mariadb-bin.000007"),
            "cya_synthetic": ("routing_dump", "mariadb-bin.000004"),  # not cya_synthetic_old's
        }
        for source, (table, log) in cases.items():
            with self.subTest(source):
                for path in self.dir.iterdir():
                    if path.name.startswith(("loaded.", "binlog-args", "interleaved")):
                        if path.is_dir():
                            shutil.rmtree(path)
                        else:
                            path.unlink()
                result = self.restore(self.interleaved(), source, "cya_restored", self.STOP)
                first = int(log.rsplit(".", 1)[1])
                self.assert_restored(
                    result,
                    table,
                    log,
                    [f"mariadb-bin.{n:06d}" for n in range(first, 9)],
                    source,
                )

    def test_another_databases_full_never_stands_in_for_the_sources(self):
        store = self.interleaved()
        # Codex on #402: another agency's full (B's) is eligible at the stop, as is the routing
        # database's, while A's first full comes after it.
        b_early = (
            f"full-{self.AGENCY_B}-{SOURCE_ID}-20260601T020010000000000Z-"
            "00000000-0000-4000-8000-000000000099.sql.gz.gpg"
        )
        (store / b_early).write_bytes(
            gzip.compress(
                b"-- CHANGE MASTER TO MASTER_LOG_FILE='mariadb-bin.000004', MASTER_LOG_POS=344;\n"
                b"CREATE TABLE b_early (id int);\n"
            )
        )
        early = "2026-06-01 02:00:30"  # after the routing and B fulls, before A's first
        result = self.restore(store, self.AGENCY_A, "cya_restored", early)
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"no full backup of {self.AGENCY_A} at or before", result.stderr)
        self.assertEqual(self.lines("created"), [])
        self.assertFalse((self.dir / "binlog-args").exists())
        self.assertFalse(any(p.name.startswith("loaded.") for p in self.dir.iterdir()))
        # The same stop restores B from that full: it was eligible, just not A's.
        b_result = self.restore(store, self.AGENCY_B, "cya_restored", early)
        self.assertEqual(b_result.returncode, 0, b_result.stderr)
        (load, _replay) = sorted(
            p for p in self.dir.iterdir() if p.name.startswith("loaded.cya_restored")
        )
        self.assertIn("CREATE TABLE b_early ", load.read_text())

    def test_a_remote_store_restores_one_agency_among_every_databases(self):
        self.interleaved(remote=True)
        result = self.remote_restore(self.AGENCY_A, "cya_restored", self.STOP)
        self.assert_restored(
            result,
            "a_dump",
            "mariadb-bin.000005",
            [
                "mariadb-bin.000005",
                "mariadb-bin.000006",
                "mariadb-bin.000007",
                "mariadb-bin.000008",
            ],
            self.AGENCY_A,
        )
        downloads = [line for line in self.lines("rclone-calls") if " copyto " in f" {line} "]
        fulls = [line for line in downloads if ".sql.gz.gpg" in line]
        self.assertEqual(len(fulls), 1)
        self.assertIn(f"full-{self.AGENCY_A}-", fulls[0])
        self.assertFalse(any("c" * 32 in line for line in downloads))  # the retired source's log

    def test_a_restore_loads_the_dump_and_replays_from_its_position_to_the_stop(self):
        store = self.store("mariadb-bin.000003", "mariadb-bin.000004", "mariadb-bin.000005")
        result = self.restore(store)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("CREATE DATABASE `cya_restored`", self.lines("created")[0])
        loads = sorted(p for p in self.dir.iterdir() if p.name.startswith("loaded.cya_restored"))
        self.assertEqual(len(loads), 2)  # the dump, then the replay
        self.assertIn("SET SESSION sql_log_bin=0;", loads[0].read_text())
        self.assertIn("CREATE TABLE synthetic", loads[0].read_text())
        replay = self.args("binlog-args")
        self.assertIn("--rewrite-db=cya_synthetic->cya_restored", replay)
        self.assertIn("--database=cya_synthetic", replay)  # filtered before the rewrite
        self.assertIn("--start-position=344", replay)
        self.assertIn(f"--stop-datetime={self.STOP}", replay)
        self.assertEqual(
            [Path(p).name for p in replay if not p.startswith("--")],
            ["mariadb-bin.000004", "mariadb-bin.000005"],  # from the dump's log, in order
        )
        self.assertEqual(self.lines("binlog-env"), ["TZ=UTC"])
        self.assertEqual(list(self.dir.glob("cya-restore.*")), [])  # work directory removed

    def test_refusals_change_nothing(self):
        store = self.store("mariadb-bin.000004")
        cases = (
            ((), "usage"),
            (("cya_synthetic", "Bad-Name", self.STOP), "bad database name"),
            (("cya_synthetic", "cya_restored", "2026-06-01T12:00"), "stop must be"),
        )
        for args, message in cases:
            with self.subTest(args=args):
                result = self.run_script(
                    "cya-restore", *((str(store), "gnupg", *args) if args else ())
                )
                self.assertEqual(result.returncode, 2)
                self.assertIn(message, result.stderr)
        (self.dir / "existing").write_text("cya_restored")
        exists = self.restore(store)
        self.assertEqual(exists.returncode, 1)
        self.assertIn("already exists", exists.stderr)
        self.assertEqual(self.lines("created"), [])

    def test_a_missing_backup_position_or_log_stops_the_restore(self):
        empty = self.dir / "empty-store"
        empty.mkdir()
        self.assertIn("no full backup", self.restore(empty).stderr)
        no_position = self.store("mariadb-bin.000004", position="", name="no-position")
        self.assertIn("no binary-log position", self.restore(no_position).stderr)
        self.assertEqual(self.lines("created"), [])
        missing_log = self.store("mariadb-bin.000005", name="gap")  # 000004 never shipped
        result = self.restore(missing_log)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("mariadb-bin.000004 was not shipped", result.stderr)
        self.assertEqual(self.lines("created"), [])  # checked before anything is created

    def test_truncated_full_backup_stops_before_target_creation(self):
        store = self.store("mariadb-bin.000004", name="truncated-full")
        full = next(store.glob("full-cya_synthetic-*.sql.gz.gpg"))
        full.write_bytes(full.read_bytes()[:-8])  # preserve the header, remove the gzip trailer
        result = self.restore(store)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid compressed full backup", result.stderr)
        self.assertEqual(self.lines("created"), [])

    def test_late_gpg_failure_stops_before_target_creation(self):
        store = self.store("mariadb-bin.000004", name="late-gpg-failure")
        result = self.run_script(
            "cya-restore",
            str(store),
            str(self.dir / "gnupg"),
            "cya_synthetic",
            "cya_restored",
            self.STOP,
            GPG_FAIL_AFTER_OUTPUT=1,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unable to decrypt full backup", result.stderr)
        self.assertEqual(self.lines("created"), [])

    def test_restore_selects_the_newest_full_at_or_before_the_stop(self):
        store = self.store("mariadb-bin.000004", name="timed")
        future = store / (
            "full-cya_synthetic-abcdefabcdefabcdefabcdefabcdefab-"
            "20260601T120001000000000Z.sql.gz.gpg"
        )
        future.write_bytes(
            gzip.compress((POSITION + "CREATE TABLE future_dump (id int);\n").encode())
        )
        result = self.restore(store)
        self.assertEqual(result.returncode, 0, result.stderr)
        loaded = sorted(p for p in self.dir.iterdir() if p.name.startswith("loaded.cya_restored"))
        self.assertIn("CREATE TABLE synthetic", loaded[0].read_text())
        self.assertNotIn("future_dump", loaded[0].read_text())

    def test_restore_rejects_when_every_full_backup_is_after_the_stop(self):
        store = self.dir / "future-only"
        store.mkdir()
        future = store / (
            "full-cya_synthetic-abcdefabcdefabcdefabcdefabcdefab-"
            "20260601T120001000000000Z.sql.gz.gpg"
        )
        future.write_bytes(
            gzip.compress((POSITION + "CREATE TABLE future_dump (id int);\n").encode())
        )
        result = self.restore(store)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no full backup", result.stderr)
        self.assertEqual(self.lines("created"), [])

    def test_a_gap_in_the_log_chain_stops_the_restore_before_anything_is_created(self):
        gap = self.store("mariadb-bin.000004", "mariadb-bin.000006", name="gap-in-middle")
        result = self.restore(gap)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "mariadb-bin.000005 was not shipped (gap before mariadb-bin.000006)", result.stderr
        )
        self.assertEqual(self.lines("created"), [])
        self.assertFalse((self.dir / "binlog-args").exists())
        unbroken = self.store(
            "mariadb-bin.000004", "mariadb-bin.000005", "mariadb-bin.000006", name="unbroken"
        )
        result = self.restore(unbroken)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("(mariadb-bin.000004 to mariadb-bin.000006)", result.stdout)

    def test_remote_restore_chooses_newest_full_and_downloads_only_required_chain(self):
        old = "full-cya_synthetic-20260601T020000Z.sql.gz.gpg"
        id_prefix = SOURCE_ID
        latest = (
            f"full-cya_synthetic-{id_prefix}-20260601T020000000000001Z-"
            "00000000-0000-4000-8000-000000000001.sql.gz.gpg"
        )
        log3 = (
            f"binlog-{id_prefix}-mariadb-bin.000003--20260601T020000000000000Z-"
            "00000000-0000-4000-8000-000000000000.gz.gpg"
        )
        log4 = (
            f"binlog-{id_prefix}-mariadb-bin.000004--20260601T020000000000002Z-"
            "00000000-0000-4000-8000-000000000002.gz.gpg"
        )
        log4_dup = (
            f"binlog-{id_prefix}-mariadb-bin.000004--20260601T020000000000002Z-"
            "00000000-0000-4000-8000-000000000003.gz.gpg"
        )
        log5 = (
            f"binlog-{id_prefix}-mariadb-bin.000005--20260601T020000000000003Z-"
            "00000000-0000-4000-8000-000000000004.gz.gpg"
        )
        log6 = (
            f"binlog-{id_prefix}-mariadb-bin.000006--20260601T020000000000004Z-"
            "00000000-0000-4000-8000-000000000005.gz.gpg"
        )
        self.remote_object(old, POSITION + "CREATE TABLE old_dump (id int);\n")
        self.remote_object(latest, POSITION + "CREATE TABLE latest_dump (id int);\n")
        self.remote_object(log3, "log mariadb-bin.000003")
        self.remote_object(log4, "log mariadb-bin.000004")
        self.remote_object(log4_dup, "log mariadb-bin.000004 duplicate attempt")
        self.remote_object(log5, "log mariadb-bin.000005")
        self.remote_object(log6, "log mariadb-bin.000006")

        result = self.remote_restore(RCLONE_LIST_EXTRA=f"zz/../{log4}")
        self.assertEqual(result.returncode, 0, result.stderr)
        loaded = sorted(p for p in self.dir.iterdir() if p.name.startswith("loaded.cya_restored"))
        self.assertIn("latest_dump", loaded[0].read_text())
        self.assertNotIn("old_dump", loaded[0].read_text())
        replay = self.args("binlog-args")
        self.assertEqual(
            [Path(path).name for path in replay if not path.startswith("--")],
            ["mariadb-bin.000004", "mariadb-bin.000005", "mariadb-bin.000006"],
        )
        copied = self.lines("rclone-calls")
        self.assertEqual(len(copied), 5)  # listing, full, and exactly the post-full log chain
        self.assertTrue(any(latest in line for line in copied))
        self.assertTrue(any(log4_dup in line for line in copied))  # newest attempt for this log
        self.assertTrue(any(log6 in line for line in copied))
        self.assertFalse(any(log3 in line for line in copied))
        self.assertFalse(any(log4 in line for line in copied))
        self.assertFalse(any("zz/../" in line for line in copied))

    def test_remote_config_and_transfer_failures_do_not_create_target(self):
        self.remote_object("full-cya_synthetic-20260601T020000Z.sql.gz.gpg", POSITION)
        self.remote_object("binlog-mariadb-bin.000004.gz.gpg", "log 4")
        no_config = self.run_script(
            "cya-restore",
            "backup:synthetic/agency",
            "gnupg",
            "cya_synthetic",
            "cya_restored",
            self.STOP,
        )
        self.assertNotEqual(no_config.returncode, 0)
        self.assertIn("recovery rclone config is required", no_config.stderr)
        listing_failure = self.remote_restore(RCLONE_LIST_FAIL=1)
        self.assertNotEqual(listing_failure.returncode, 0)
        self.assertEqual(self.lines("created"), [])
        transfer_failure = self.remote_restore(RCLONE_FAIL=1)
        self.assertNotEqual(transfer_failure.returncode, 0)
        self.assertEqual(self.lines("created"), [])

    def test_remote_restore_ignores_unrelated_malformed_objects_and_separates_source_chains(self):
        source_a = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        source_b = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
        full = (
            f"full-cya_synthetic-{source_b}-20260601T020000000000001Z-"
            "00000000-0000-4000-8000-000000000001.sql.gz.gpg"
        )
        log4 = (
            f"binlog-{source_b}-mariadb-bin.000004--20260601T020000000000002Z-"
            "00000000-0000-4000-8000-000000000002.gz.gpg"
        )
        log5_from_old_host = (
            f"binlog-{source_a}-mariadb-bin.000005--20260601T020000000000003Z-"
            "00000000-0000-4000-8000-000000000003.gz.gpg"
        )
        self.remote_object(full, POSITION + "CREATE TABLE source_b_dump (id int);\n")
        self.remote_object(log4, "log mariadb-bin.000004")
        self.remote_object(log5_from_old_host, "old host reused log sequence")
        self.remote_object("unrelated.notes", "not a backup object")
        self.remote_object("unrelated$.notes", "malformed unrelated object")
        self.remote_object("binlog-unrelated-malformed", "not a valid log object")
        result = self.remote_restore()
        self.assertEqual(result.returncode, 0, result.stderr)
        replay = self.args("binlog-args")
        self.assertEqual(
            [Path(path).name for path in replay if not path.startswith("--")],
            ["mariadb-bin.000004"],
        )
