import importlib.util
import subprocess
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("colab_job", Path(__file__).parent.parent / "scripts" / "colab_job.py")
colab_job = importlib.util.module_from_spec(spec)
spec.loader.exec_module(colab_job)


def test_env_copies_a_bare_name_from_here_so_secrets_stay_off_the_command_line(monkeypatch):
    monkeypatch.setenv("SOME_TOKEN", "s3cret")
    assert colab_job.job_env(["SOME_TOKEN", "MODE=fast"]) == {"SOME_TOKEN": "s3cret", "MODE": "fast"}
    monkeypatch.delenv("SOME_TOKEN")
    with pytest.raises(SystemExit):
        colab_job.job_env(["SOME_TOKEN"])


def test_rc_of_reads_the_exit_code_only_once_the_job_ended():
    assert colab_job.rc_of("log line\n@@RC running\n@@OK") is None
    assert colab_job.rc_of("@@RC 0\n@@OK") == 0
    assert colab_job.rc_of("@@RC 3\n@@OK") == 3


def test_start_code_is_valid_python_and_quotes_args():
    code = colab_job.start_code("job.py", ["--name", "it's"], {"A": 'x"y'})
    compile(code, "start", "exec")
    assert "job.pid" in code and "job.rc" in code


class FakeColab:
    def __init__(self, polls):
        self.polls, self.calls, self.torn_down = list(polls), [], False

    def assignments(self):
        return 0

    def run(self, *args, code=None, timeout=900):
        self.calls.append(args)
        if args[0] == "download":
            Path(args[-1]).write_text("x")
        return subprocess.CompletedProcess(args, 0, "", "")

    def remote(self, code, tries=4):
        if "@@MISSING" in code:
            return "@@MISSING []\n@@OK"
        if "@@RC" in code:
            return self.polls.pop(0)
        return "@@OK"

    def teardown(self):
        self.torn_down = True


@pytest.mark.parametrize("polls, rc", [(["@@RC running", "@@RC 0"], 0), (["@@RC 2"], 2)])
def test_main_returns_the_job_exit_code_and_always_tears_down(tmp_path, monkeypatch, polls, rc):
    script = tmp_path / "job.py"
    script.write_text("print(1)")
    fake = FakeColab(polls)
    monkeypatch.setattr(colab_job, "Colab", lambda exe: fake)
    monkeypatch.setattr(colab_job, "colab_cli", lambda explicit: Path("colab"))
    monkeypatch.setattr(colab_job, "POLL_SECONDS", 0)
    assert colab_job.main([str(script), "--out", str(tmp_path / "out"), "--download", "out/a.txt"]) == rc
    assert fake.torn_down
    assert ("download", "-s", "job", "/content/out/a.txt", str(tmp_path / "out" / "out" / "a.txt")) in fake.calls


def test_main_tears_down_when_the_vm_cannot_be_had(tmp_path, monkeypatch):
    script = tmp_path / "job.py"
    script.write_text("print(1)")
    fake = FakeColab([])
    fake.run = lambda *args, code=None, timeout=900: subprocess.CompletedProcess(args, 1, "", "")
    monkeypatch.setattr(colab_job, "Colab", lambda exe: fake)
    monkeypatch.setattr(colab_job, "colab_cli", lambda explicit: Path("colab"))
    assert colab_job.main([str(script), "--out", str(tmp_path)]) == 1
    assert fake.torn_down
