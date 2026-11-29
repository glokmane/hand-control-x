"""Optional CTranslate2 backend for the same NLLB checkpoint."""
from pathlib import Path

from .subtitles import LANGUAGES


class Int8Models:
    def __init__(self, directory, profile):
        self.directory = Path(directory).resolve()
        weights = self.directory / "model.bin"
        self.cache_version = ("nllb-ct2-int8-v1", str(weights), weights.stat().st_mtime_ns)
        self.profile = profile
        self.tokenizer = self.translator = None

    def translate(self, text, source, target):
        if source == target or source not in LANGUAGES:
            return text
        if self.tokenizer is None:
            from ctranslate2 import Translator
            from transformers import AutoTokenizer

            self.tokenizer = AutoTokenizer.from_pretrained(str(self.directory), local_files_only=True,
                                                           src_lang=LANGUAGES[source])
            self.translator = Translator(str(self.directory), device="cpu", compute_type="int8",
                                         inter_threads=1, intra_threads=4)
        self.tokenizer.src_lang = LANGUAGES[source]
        ids = self.tokenizer.encode(text)
        tokens = self.tokenizer.convert_ids_to_tokens(ids)
        limit = min(192, max(32, 4 * len(ids)))
        result = self.translator.translate_batch([tokens], target_prefix=[[LANGUAGES[target]]],
                                                  beam_size=1, max_decoding_length=limit + 1,
                                                  return_scores=False)
        decoded = self.tokenizer.decode(self.tokenizer.convert_tokens_to_ids(result[0].hypotheses[0]),
                                        skip_special_tokens=True)
        return self.profile.apply_translation_terms(decoded, text, source, target)
