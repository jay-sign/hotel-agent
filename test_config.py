from argparse import Namespace
from pathlib import Path
import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from hotel_agent import main
from hotel_config import Settings, load_settings


class SettingsTests(unittest.TestCase):
    def test_reads_real_dotenv_form_and_hides_key_in_repr(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / ".env"
            path.write_text(
                '# local config\nHOTEL_API_KEY="fictional-secret"\nHOTEL_GEMINI_MODEL=auto\n',
                encoding="utf-8-sig",
            )
            with patch.dict(os.environ, {}, clear=True):
                settings = load_settings(path)
        self.assertEqual(settings, Settings("fictional-secret", "auto"))
        self.assertNotIn("fictional-secret", repr(settings))

    def test_environment_overrides_file(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / ".env"
            path.write_text("HOTEL_API_KEY=file-value\nHOTEL_GEMINI_MODEL=auto\n", encoding="utf-8")
            with patch.dict(os.environ, {"HOTEL_API_KEY": "process-value", "HOTEL_GEMINI_MODEL": "fast"}, clear=True):
                self.assertEqual(load_settings(path), Settings("process-value", "fast"))

    def test_missing_file_uses_defaults(self):
        with TemporaryDirectory() as folder, patch.dict(os.environ, {}, clear=True):
            self.assertEqual(load_settings(Path(folder) / ".env"), Settings("", "auto"))

    def test_preflight_does_not_prompt_for_a_hotel_key(self):
        args = Namespace(check_ai=True, rules_only=False, gemini_model=None)
        with (
            patch("hotel_agent.argparse.ArgumentParser.parse_args", return_value=args),
            patch("hotel_agent.load_settings", return_value=Settings("", "fast")),
            patch("hotel_agent.check_ai", return_value=True) as preflight,
            patch("hotel_agent.getpass") as prompt,
        ):
            self.assertEqual(main(), 0)
        preflight.assert_called_once_with("fast")
        prompt.assert_not_called()


if __name__ == "__main__":
    unittest.main()
