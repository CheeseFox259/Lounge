import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from lounge import cli_capabilities
from lounge.result import LoungeError


class CliCapabilitiesTest(unittest.TestCase):
    def tearDown(self):
        cli_capabilities.clear_capability_cache()

    def test_accepts_arbitrary_and_unparseable_version_when_capabilities_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = Path(tmp)
            codex = bin_dir / "codex"
            codex.write_text(
                "#!/bin/sh\n"
                "if [ \"$1\" = \"--version\" ]; then echo 'custom-dev-build+abc'; exit 0; fi\n"
                "if [ \"$1\" = \"features\" ] && [ \"$2\" = \"list\" ]; then\n"
                "  printf 'multi_agent\\tdeprecated\\ttrue\\nmulti_agent_v2\\tstable\\ttrue\\nremote_control\\tremoved\\tfalse\\n'\n"
                "  exit 0\n"
                "fi\n"
                "echo 'Usage: codex --sandbox <MODE> --disable <FEATURE> -c, --config <k=v> features'\n"
                "exit 0\n"
            )
            codex.chmod(0o700)
            caps = cli_capabilities.probe_codex_managed_terminal(str(codex), env={"PATH": str(bin_dir)})
            self.assertEqual(caps.version, "custom-dev-build+abc")
            self.assertIsNone(caps.version_diagnostic)
            self.assertIn("multi_agent", caps.disable_features)
            self.assertIn("multi_agent_v2", caps.disable_features)
            self.assertNotIn("remote_control", caps.disable_features)
            self.assertTrue(caps.supports_sandbox)

    def test_records_version_diagnostic_without_rejecting_when_capabilities_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = Path(tmp)
            codex = bin_dir / "codex"
            codex.write_text(
                "#!/bin/sh\n"
                "if [ \"$1\" = \"--version\" ]; then exit 2; fi\n"
                "echo 'Usage: codex --sandbox <MODE> --disable <FEATURE>'\n"
                "exit 0\n"
            )
            codex.chmod(0o700)
            caps = cli_capabilities.probe_codex_managed_terminal(str(codex), env={"PATH": str(bin_dir)})
            self.assertEqual(caps.version, "unknown")
            self.assertIsNotNone(caps.version_diagnostic)
            self.assertTrue(caps.supports_sandbox)

    def test_blocks_when_multi_agent_enabled_without_disable_or_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = Path(tmp)
            codex = bin_dir / "codex"
            codex.write_text(
                "#!/bin/sh\n"
                "if [ \"$1\" = \"--version\" ]; then echo 'codex-cli 9.9.9'; exit 0; fi\n"
                "if [ \"$1\" = \"features\" ] && [ \"$2\" = \"list\" ]; then\n"
                "  printf 'collab\\tstable\\ttrue\\n'\n"
                "  exit 0\n"
                "fi\n"
                "echo 'Usage: codex --sandbox <MODE> features'\n"
                "exit 0\n"
            )
            codex.chmod(0o700)
            with self.assertRaises(LoungeError) as caught:
                cli_capabilities.probe_codex_managed_terminal(str(codex), env={"PATH": str(bin_dir)})
            self.assertEqual(caught.exception.code, 3)
            self.assertIn("collab", str(caught.exception))

    def test_blocks_when_sandbox_flag_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = Path(tmp)
            codex = bin_dir / "codex"
            codex.write_text(
                "#!/bin/sh\n"
                "if [ \"$1\" = \"--version\" ]; then echo 'codex-cli 0.999.0'; exit 0; fi\n"
                "echo 'Usage: codex --disable <FEATURE>'\n"
                "exit 0\n"
            )
            codex.chmod(0o700)
            with self.assertRaises(LoungeError) as caught:
                cli_capabilities.probe_codex_managed_terminal(str(codex), env={"PATH": str(bin_dir)})
            self.assertEqual(caught.exception.code, 3)
            self.assertIn("--sandbox", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
