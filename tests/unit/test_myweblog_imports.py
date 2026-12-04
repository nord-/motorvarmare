import subprocess
import sys


def test_myweblog_service_does_not_import_core():
    code = ("import sys, motorvarmare.myweblog.service; "
            "sys.exit(1 if any(m == 'motorvarmare.core' or m.startswith('motorvarmare.core.') "
            "for m in sys.modules) else 0)")
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
