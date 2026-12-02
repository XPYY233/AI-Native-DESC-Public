"""Closed-set engineering fixture child; no shell or user code."""
import sys
if len(sys.argv)!=2 or sys.argv[1] not in ('echo-ok','echo-fail'):raise SystemExit(64)
if sys.argv[1]=='echo-ok':
    sys.stdout.write('engineering fixture completed\n');raise SystemExit(0)
sys.stderr.write('engineering fixture failed\n');raise SystemExit(3)
