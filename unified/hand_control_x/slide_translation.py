"""Optional CTranslate2 backend for the same NLLB checkpoint."""
import os
from pathlib import Path

from .subtitles import LANGUAGES


def local_int8_directory():
    local = os.environ.get("LOCALAPPDATA")
    if local:
        directory = Path(local) / "AIR-MOUSE-X" / "nllb-600m-ct2-int8"
        required = ("config.json", "model.bin", "shared_vocabulary.json", "tokenizer.json")
        if all((directory / filename).is_file() for filename in required):
            return directory
    return None


class Int8Models:
    def __init__(self, directory, profile, *, workers=1):
        self.directory = Path(directory).resolve()
        weights = self.directory / "model.bin"
        self.cache_version = ("nllb-ct2-int8-v1", str(weights), weights.stat().st_mtime_ns)
        self.profile = profile
        self.workers = workers
        self.tokenizer = self.translator = None

    def load(self):
        if self.translator is not None:
            return
        from ctranslate2 import Translator
        from tokenizers import Tokenizer

        self.tokenizer = Tokenizer.from_file(str(self.directory / "tokenizer.json"))
        threads = min(6, max(1, (os.cpu_count() or 2) // self.workers))
        self.translator = Translator(str(self.directory), device="cpu", compute_type="int8",
                                     inter_threads=self.workers, intra_threads=threads)

    def translate(self, text, source, target):
        if source == target or source not in LANGUAGES:
            return text
        self.load()
        # NLLB encodes the source language before the text and ends the input with EOS.
        tokens = [LANGUAGES[source], *self.tokenizer.encode(text, add_special_tokens=False).tokens, "</s>"]
        limit = min(192, max(32, 4 * len(tokens)))
        result = self.translator.translate_batch([tokens], target_prefix=[[LANGUAGES[target]]],
                                                  beam_size=1, max_decoding_length=limit + 1,
                                                  return_scores=False)
        ids = [self.tokenizer.token_to_id(token) for token in result[0].hypotheses[0]]
        decoded = self.tokenizer.decode(ids, skip_special_tokens=True)
        return self.profile.apply_translation_terms(decoded, text, source, target)
