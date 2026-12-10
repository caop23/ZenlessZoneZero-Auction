import os
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from auction import live, vision


class OcrRuntimeTests(unittest.TestCase):
    def test_capture_preflight_and_recognition_share_data_without_launcher(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "ocr-data"
            data.mkdir()
            for lang in ("chi_sim","eng"):
                (data / (lang + ".traineddata")).touch()
            def run(command, **kwargs):
                self.assertEqual(kwargs["env"]["TESSDATA_PREFIX"],str(data))
                if "--list-langs" in command:
                    return CompletedProcess(command,0,b"eng\nchi_sim\n",b"")
                self.assertIn("tessedit_create_tsv=1",command)
                return CompletedProcess(command,0,b"level\ttext",b"")
            with patch.dict(os.environ,TESSDATA_PREFIX=""), patch.object(vision.sys,"prefix",str(root/"venv")), \
                 patch.object(vision,"__file__",str(root/"app"/"auction"/"vision.py")), \
                 patch.object(vision,"ocr_executable",return_value="tesseract"), patch.object(vision.subprocess,"run",side_effect=run):
                live.check_ocr({})
                self.assertEqual(vision.run_ocr("tesseract",b"runtime-fixture","chi_sim+eng",6,"",tsv=True),"level\ttext")
                self.assertFalse(os.environ["TESSDATA_PREFIX"])
                self.assertFalse(vision.ocr_environment("chi_sim+jpn").get("TESSDATA_PREFIX"))

    def test_explicit_language_directory_has_priority(self):
        with patch.dict(os.environ,TESSDATA_PREFIX="configured-data"):
            self.assertEqual(vision.ocr_environment("chi_sim+eng")["TESSDATA_PREFIX"],"configured-data")
