import pytest

import d2_trader
from d2_trader import __main__ as cli


def test_version_is_declared():
    assert d2_trader.__version__


def test_default_command_is_the_dashboard():
    assert cli.build_parser().parse_args([]).command is None


def test_run_needs_a_real_job():
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["run", "nonsense"])


def test_run_accepts_each_job():
    for job in ("seasons", "catalog", "traderie", "rates", "goods"):
        assert cli.build_parser().parse_args(["run", job]).job == job


def test_diablo2io_sales_are_no_longer_a_job():
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["run", "diablo2io"])


def test_rune_value_defaults_to_softcore_ladder_rotw():
    args = cli.build_parser().parse_args(["rune-value", "Lo"])
    assert args.rune == "lo"
    assert cli.market_from(args) == cli.MarketKey("PC", "softcore", True, "rotw")


def test_rune_value_reads_every_market_dimension():
    argv = ["rune-value", "ber", "--mode", "hardcore", "--non-ladder", "--version", "lod"]
    args = cli.build_parser().parse_args(argv)
    assert cli.market_from(args) == cli.MarketKey("PC", "hardcore", False, "lod")


def test_rune_value_refuses_what_is_not_a_rune():
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["rune-value", "enigma"])


def test_rune_value_prints_the_report(monkeypatch, capsys):
    monkeypatch.setattr(cli, "run_async", lambda coroutine: coroutine.close() or ["Lo: 9 Ist"])
    assert cli.main(["rune-value", "lo"]) == 0
    assert "Lo: 9 Ist" in capsys.readouterr().out


def fake_run(status):
    class Run:
        job, records, detail = "x", 0, None

    Run.status = status
    return Run


@pytest.mark.parametrize(("status", "code"), [("ok", 0), ("disabled", 0), ("blocked", 1)])
def test_exit_code_reports_the_job(monkeypatch, capsys, status, code):
    monkeypatch.setattr(cli, "run_async", lambda coroutine: coroutine.close() or fake_run(status))
    assert cli.main(["run", "seasons"]) == code
    assert status in capsys.readouterr().out


def test_serve_starts_the_app_factory(monkeypatch):
    calls = []
    monkeypatch.setattr(cli.uvicorn, "run", lambda *a, **k: calls.append((a, k)))
    assert cli.main([]) == 0
    assert calls[0][0] == (cli.create_app,)
    assert calls[0][1]["factory"] is True


def test_serve_watches_for_a_new_release(monkeypatch):
    watched = []
    monkeypatch.setattr(cli.uvicorn, "run", lambda *a, **k: None)
    monkeypatch.setattr(cli, "watch_in_background", watched.append)
    monkeypatch.setenv("D2_TRADER_RELEASE", "sha:code")
    assert cli.main(["serve"]) == 0
    assert watched[0].commit == "sha"


def test_worker_runs_the_schedule(monkeypatch):
    ran = []
    monkeypatch.setattr(cli, "run_async", lambda coroutine: ran.append(coroutine.close()))
    assert cli.main(["worker"]) == 0
    assert len(ran) == 1


def test_run_async_finishes_a_coroutine():
    async def answer():
        return 42

    assert cli.run_async(answer()) == 42


async def test_a_named_job_runs_end_to_end(monkeypatch, sessions, settings):
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(cli, "make_sessions", lambda _engine: sessions)
    monkeypatch.setattr(cli, "make_engine", lambda _url: None)
    run = await cli.run_named_job("traderie")
    assert run.status == "disabled"
