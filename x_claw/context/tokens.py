"""Local, model-selected token estimates; never download files during a request."""
import json
import logging
from functools import lru_cache
from pathlib import Path

logger = logging.getLogger(__name__)


@lru_cache(maxsize=16)
def _load(path, modified, size):
    try:
        from tokenizers import Tokenizer
        tokenizer = Tokenizer.from_file(path)
        # A tokenizer's saved inference limits must not hide overflowing input.
        tokenizer.no_truncation()
        tokenizer.no_padding()
        return tokenizer
    except Exception as exc:
        logger.warning('Tokenizer unavailable (%s); using conservative UTF-8 estimate: %s', path, type(exc).__name__)
        return None


def tokenizer_for(model):
    if model is None or not model.tokenizer_path:
        return None
    path = Path(model.tokenizer_path).expanduser()
    try:
        stat = path.stat()
    except OSError:
        return None
    return _load(str(path.resolve()), stat.st_mtime_ns, stat.st_size)


def estimate(messages, tools, model=None):
    """Count serialized content and reserve framing/template overhead.

    Even a matching tokenizer is an estimate: providers render chat and tools
    differently. ContextBuilder keeps its additional 20 percent safety margin.
    """
    tokenizer = tokenizer_for(model)
    text = json.dumps(messages, ensure_ascii=False) + json.dumps(tools, ensure_ascii=False)
    count = len(tokenizer.encode(text, add_special_tokens=False).ids) if tokenizer else len(text.encode('utf-8'))
    return count + 32 * len(messages) + (64 * len(tools) if tokenizer else 0)


def method(model):
    return 'local_tokenizer' if tokenizer_for(model) else 'utf8_conservative'
