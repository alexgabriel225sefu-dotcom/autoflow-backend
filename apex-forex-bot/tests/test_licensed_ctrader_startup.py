"""A licence-only container gets an actionable refusal without plaintext fallback."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

root = Path(__file__).resolve().parents[1]
env = {
    key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR") if key in os.environ
}
env.update({"APP_ENV": "production", "PRODUCT": "forex", "LICENSE_KEY": "test-license",
            "DATA_DIR": tempfile.mkdtemp(prefix="licensed-startup-")})
command = [sys.executable, "-c", "from apex import user_store"]

result = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True)
assert result.returncode
assert "A LICENSE_KEY is not an encryption key" in result.stderr
assert "CTRADER_CONTAINER_MIGRATION.md" in result.stderr
assert "test-license" not in result.stderr + result.stdout

from cryptography.fernet import Fernet

env["TOKEN_ENCRYPTION_KEY"] = Fernet.generate_key().decode()
result = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True)
assert result.returncode
assert "A LICENSE_KEY does not provision Redis" in result.stderr
assert "CTRADER_CONTAINER_MIGRATION.md" in result.stderr
assert env["TOKEN_ENCRYPTION_KEY"] not in result.stderr + result.stdout
print("Licensed cTrader startup failures are safe and actionable")
