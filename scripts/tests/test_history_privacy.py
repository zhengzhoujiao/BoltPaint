import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest


spec = importlib.util.spec_from_file_location("history_privacy", Path(__file__).parents[1] / "sanitize_git_history.py")
history = importlib.util.module_from_spec(spec)
spec.loader.exec_module(history)


class HistoryPrivacyTests(unittest.TestCase):
    def test_check_finds_old_ancestors_without_echoing_values_or_mutating_history(self):
        with tempfile.TemporaryDirectory(prefix="boltpaint-history-test-") as temp:
            repo = Path(temp)
            def git(*args, **kwargs):
                return subprocess.check_output(["git", *args], cwd=repo, stderr=subprocess.DEVNULL, **kwargs)
            git("init", "-b", "main")
            git("config", "user.name", "Private Test Person")
            git("config", "user.email", "private-test@example.com")
            git("config", "commit.gpgsign", "false")
            (repo / "backend/database").mkdir(parents=True)
            file = repo / "backend/database/init_db.py"
            file.write_text('{\n    "phone": "13900000000",\n}\n', encoding="utf-8")
            git("add", ".")
            git("commit", "-m", "test fixture")
            git("config", "user.name", history.NAME)
            git("config", "user.email", history.EMAIL)
            file.write_bytes(history.sanitize("backend/database/init_db.py", file.read_bytes()))
            git("add", ".")
            git("commit", "-m", "remove current fixture")
            before_head = git("rev-parse", "HEAD")
            before_objects = git("count-objects", "-v")
            original_git = history.git
            history.git = lambda *args, **kwargs: original_git_in_repo(git, *args, **kwargs)
            try:
                captured = io.StringIO()
                with contextlib.redirect_stdout(captured):
                    status = history.check_history(["HEAD"])
                report = json.loads(captured.getvalue())
            finally:
                history.git = original_git
            self.assertEqual(status, 1)
            self.assertEqual(report["commits_checked"], 2)
            self.assertIn("private_content", [row["kind"] for row in report["findings"]])
            for secret in ("13900000000", "Private Test Person", "private-test@example.com"):
                self.assertNotIn(secret, captured.getvalue())
            self.assertEqual(git("rev-parse", "HEAD"), before_head)
            self.assertEqual(git("count-objects", "-v"), before_objects)
            self.assertEqual(git("status", "--porcelain"), b"")

    def test_sanitize_removes_only_known_private_content(self):
        original = b'The deployed project lives at `/srv/private-project`.\nOther documentation stays.\n'
        cleaned = history.sanitize("deploy/README.md", original)
        self.assertNotIn(b"/srv/private-project", cleaned)
        self.assertIn(b"Other documentation stays.", cleaned)
        self.assertEqual(history.sanitize("deploy/README.md", cleaned), cleaned)


def original_git_in_repo(git, *args, data=None, env=None):
    return git(*args, input=data, env=env)


if __name__ == "__main__":
    unittest.main()
