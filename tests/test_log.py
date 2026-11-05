import io
import json
import subprocess
import sys

from ragrock import DocumentExtractor, disable_logging, setup_logging
from ragrock.log import logger


def test_silent_by_default():
    code = (
        "import io, sys; from loguru import logger; buf = io.StringIO(); logger.remove(); "
        "logger.add(buf); import ragrock; "
        "ragrock.DocumentExtractor().extract(b'<a>x</a>'); print(repr(buf.getvalue()))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "''"


def test_env_var_enables_logging():
    code = "import ragrock; ragrock.DocumentExtractor().extract(b'<a>x</a>')"
    env = {"RAGROCK_LOG_LEVEL": "debug", "PATH": ""}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env)
    assert "extracting as xml" in out.stderr


def test_setup_logging_levels_and_replace():
    buf = io.StringIO()
    setup_logging("DEBUG", sink=buf, fmt="{level}|{message}")
    DocumentExtractor().extract(b"<a>x</a>", file_name="a.xml")
    assert "DEBUG|a.xml: loaded 8 bytes" in buf.getvalue()
    assert "DEBUG|a.xml: type xml" in buf.getvalue()

    second = io.StringIO()
    setup_logging("WARNING", sink=second)  # replaces the previous sink
    DocumentExtractor().extract(b"<a>x</a>")
    assert second.getvalue() == "" and "<bytes>" not in buf.getvalue()


def test_only_ragrock_filter_and_json(tmp_path):
    buf = io.StringIO()
    setup_logging("INFO", sink=buf, serialize=True)
    logger.bind().info("from the app")  # name is this test module, not ragrock
    from ragrock.pipeline import Pipeline

    from .test_pipeline import AddOne

    Pipeline(AddOne()).collect_sync([1])
    records = [json.loads(line)["record"] for line in buf.getvalue().splitlines()]
    assert records and all(r["name"].startswith("ragrock") for r in records)

    path = tmp_path / "ragrock.log"
    setup_logging("INFO", sink=path)
    Pipeline(AddOne()).collect_sync([1])
    disable_logging()
    assert "pipeline done" in path.read_text()
