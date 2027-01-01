import json
import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
WRANGLER_PATH = REPO_ROOT / "wrangler.jsonc"
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "ci-cd.yml"
DEMO_RUNBOOK_PATH = REPO_ROOT / "ops" / "openfda-demo.md"
EVALS_RUNBOOK_PATH = REPO_ROOT / "ops" / "openfda-evals.md"
OPS_README_PATH = REPO_ROOT / "ops" / "README.md"
ROOT_README_PATH = REPO_ROOT / "README.md"


def _strip_jsonc_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    return re.sub(r"^\s*//.*$", "", text, flags=re.MULTILINE)


def _extract_job_block(workflow_text: str, job_name: str) -> str:
    pattern = rf"^  {re.escape(job_name)}:\n(.*?)(?=^  [a-zA-Z0-9_-]+:\n|\Z)"
    match = re.search(pattern, workflow_text, flags=re.MULTILINE | re.DOTALL)
    if not match:
        raise AssertionError(f"Missing job '{job_name}' in {WORKFLOW_PATH}")
    return match.group(1)


class DemoDeployConfigTests(unittest.TestCase):
    def test_wrangler_jsonc_configures_assets_only_worker_without_script(self):
        self.assertTrue(WRANGLER_PATH.is_file(), f"Missing {WRANGLER_PATH}")
        config = json.loads(_strip_jsonc_comments(WRANGLER_PATH.read_text(encoding="utf-8")))
        self.assertEqual(config["name"], "healthbeauty-demo")
        self.assertNotIn("main", config)
        self.assertIs(config["workers_dev"], True)
        self.assertEqual(
            config["assets"],
            {
                "directory": "./frontend/dist-demo",
                "not_found_handling": "404-page",
            },
        )

    def test_deploy_demo_job_enforces_main_only_concurrency_sha_pins_and_smoke_test(self):
        workflow_text = WORKFLOW_PATH.read_text(encoding="utf-8")
        dbt_block = _extract_job_block(workflow_text, "dbt-evals")
        self.assertIn("evals.demo_summary", dbt_block)
        upload_match = re.search(r"uses:\s*(actions/upload-artifact@\S+)", dbt_block)
        self.assertIsNotNone(upload_match, "Expected upload-artifact step in dbt-evals")
        self.assertRegex(
            upload_match.group(1),
            r"^actions/upload-artifact@[0-9a-f]{40}$",
        )

        deploy_block = _extract_job_block(workflow_text, "deploy-demo")
        self.assertRegex(deploy_block, r"needs:\s*\[validate,\s*dbt-evals\]")
        self.assertIn(
            "if: github.event_name == 'push' && github.ref == 'refs/heads/main'",
            deploy_block,
        )
        self.assertIn("concurrency:", deploy_block)
        self.assertIn("group:", deploy_block)
        self.assertRegex(deploy_block, r"timeout-minutes:\s*\d+")

        perm_match = re.search(r"    permissions:\n((?:      .+\n)+)", deploy_block)
        self.assertIsNotNone(perm_match, "Expected minimal permissions block in deploy-demo")
        self.assertEqual(perm_match.group(1).strip(), "contents: read")

        uses_refs = re.findall(r"uses:\s*(\S+)", deploy_block)
        self.assertGreaterEqual(len(uses_refs), 4)
        for ref in uses_refs:
            self.assertRegex(
                ref,
                r"^[A-Za-z0-9_-]+/[A-Za-z0-9._-]+@[0-9a-f]{40}$",
                f"Action must be pinned to 40-char commit SHA: {ref}",
            )

        self.assertRegex(deploy_block, r'wranglerVersion:\s*"4\.177\.0"')
        self.assertIn("secrets.CLOUDFLARE_API_TOKEN", deploy_block)
        self.assertIn("secrets.CLOUDFLARE_ACCOUNT_ID", deploy_block)
        self.assertIn("node scripts/build.mjs --demo --summary", deploy_block)
        self.assertIn("pipeline-summary.json", deploy_block)

        for smoke_token in (
            "deployment-url",
            "/pipeline-summary.json",
            "commit_sha",
            "/api/modules",
            "content-security-policy",
            "404",
        ):
            self.assertIn(smoke_token, deploy_block)

        fetch_calls = re.findall(r"await fetch\((.*?)\);", deploy_block, flags=re.DOTALL)
        self.assertEqual(len(fetch_calls), 3)
        for call in fetch_calls:
            self.assertIn("AbortSignal.timeout(10000)", call)

    def test_runbook_and_readme_document_setup_without_hardcoded_test_counts(self):
        self.assertTrue(DEMO_RUNBOOK_PATH.is_file(), f"Missing {DEMO_RUNBOOK_PATH}")
        runbook = DEMO_RUNBOOK_PATH.read_text(encoding="utf-8")
        for expected in (
            "healthbeauty-demo",
            "workers.dev",
            "Account API",
            "Editor",
            "CLOUDFLARE_API_TOKEN",
            "CLOUDFLARE_ACCOUNT_ID",
            "Rollback",
            "Revoke",
            "Troubleshooting",
            "7003",
            "10000",
            "9109",
            "Re-run failed jobs",
        ):
            self.assertIn(expected, runbook)
        self.assertIsNone(
            re.search(r"\b[0-9a-f]{32}\b", runbook, flags=re.IGNORECASE),
            "Runbook must not contain a real 32-hex Cloudflare Account ID",
        )

        ops_readme = OPS_README_PATH.read_text(encoding="utf-8")
        self.assertIn("openfda-demo.md", ops_readme)

        evals_runbook = EVALS_RUNBOOK_PATH.read_text(encoding="utf-8")
        self.assertNotIn("53/57", evals_runbook)
        self.assertNotIn("57 unit", evals_runbook)

        root_readme = ROOT_README_PATH.read_text(encoding="utf-8")
        self.assertIn("ops/openfda-demo.md", root_readme)
        self.assertIn("Live demo", root_readme)
        self.assertIn("https://healthbeauty-demo.vuthanhlong.workers.dev", root_readme)
        self.assertNotIn("pending initial merge", root_readme)
        self.assertIn("badge.svg", root_readme)
        self.assertNotIn("57 Python tests", root_readme)
        self.assertNotIn("53/57", root_readme)
        self.assertNotIn("6 Node tests", root_readme)


if __name__ == "__main__":
    unittest.main()
