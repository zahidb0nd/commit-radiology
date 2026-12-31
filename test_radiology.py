import os
import subprocess
import tempfile
import unittest

import radiology


def _git(cwd, *args, env=None):
    subprocess.run(["git", "-C", cwd, *args], check=True, capture_output=True, text=True, env=env)


def _commit(cwd, author, email, date_iso, msg, files):
    for rel, content in files.items():
        full = os.path.join(cwd, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as fh:
            fh.write(content)
    _git(cwd, "add", ".")
    env = os.environ.copy()
    env.update(
        {
            "GIT_AUTHOR_NAME": author,
            "GIT_AUTHOR_EMAIL": email,
            "GIT_COMMITTER_NAME": author,
            "GIT_COMMITTER_EMAIL": email,
            "GIT_AUTHOR_DATE": date_iso,
            "GIT_COMMITTER_DATE": date_iso,
        }
    )
    _git(cwd, "commit", "-m", msg, env=env)


class TestCommitRadiology(unittest.TestCase):
    def test_analyze_detects_hotspots_coupling_and_bus_factor(self):
        with tempfile.TemporaryDirectory() as tmp:
            _git(tmp, "init")
            _commit(tmp, "Alice", "a@x.com", "2026-01-05T10:00:00+00:00", "feat: core engine", {
                "src/engine.py": "a = 1\n" * 10,
                "src/config.py": "cfg = True\n",
            })
            _commit(tmp, "Alice", "a@x.com", "2026-01-06T23:30:00+00:00", "fix: engine config drift", {
                "src/engine.py": "a = 2\n" * 14,
                "src/config.py": "cfg = False\n",
            })
            _commit(tmp, "Bob", "b@x.com", "2026-01-10T14:00:00+00:00", "feat: ui layer", {
                "src/ui.py": "print('hi')\n" * 5,
            })

            report = radiology.analyze(tmp, min_coupling=2)
            self.assertEqual(report["total_commits"], 3)
            self.assertEqual(report["total_authors"], 2)
            self.assertEqual(report["bus_factor_50"], 1)
            self.assertGreater(report["late_night_ratio"], 30.0)
            self.assertGreater(report["fix_ratio"], 30.0)
            self.assertEqual(report["hotspots"][0]["path"], "src/engine.py")
            self.assertEqual(len(report["coupling"]), 1)
            self.assertEqual(report["coupling"][0]["co_changes"], 2)

            html_doc = radiology.render_html(report)
            self.assertIn("Commit Radiology X-Ray", html_doc)
            self.assertIn("src/engine.py", html_doc)

            term_doc = radiology.render_terminal(report)
            self.assertIn("CHURN HOTSPOTS", term_doc)


if __name__ == "__main__":
    unittest.main()
