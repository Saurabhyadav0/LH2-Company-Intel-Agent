import sqlalchemy as sa
from conftest import table

from app import db, judge, pipeline


def run(sheet):
    return pipeline.execute("test", sheet=sheet)


def count(t):
    return db.one(sa.select(sa.func.count().label("n")).select_from(t))["n"]


def test_new_row_becomes_a_verdict_in_the_sheet_and_database(database, world, make_sheet):
    sheet = make_sheet(["Acme", "https://www.acme.com"])
    assert run(sheet)["stats"] == {"judged": 1, "waiting": 0, "failed": 0, "synced": 1}
    row = table(sheet)[0]
    assert (row["Status"], row["Fit"], row["Confidence"]) == ("done", "strong fit", "75%")
    assert "O1 opensource" in row["Evidence"] and row["Follow-up question"]
    assert count(db.signals) == 4 and count(db.verdicts) == 1


def test_rerun_does_nothing_and_duplicates_nothing(database, world, make_sheet):
    sheet = make_sheet(["Acme", "acme.com"], ["ACME Inc", "http://www.acme.com/about"])
    run(sheet)
    run(sheet)
    assert world["calls"] == ["acme.com"]
    assert count(db.companies) == 1 and count(db.verdicts) == 1 and len(table(sheet)) == 2
    assert [r["Fit"] for r in table(sheet)] == ["strong fit"] * 2
    assert not pipeline.has_work(sheet)


def test_a_dead_website_does_not_stop_the_run(database, world, make_sheet):
    world["site_error"].add("bad.com")
    sheet = make_sheet(["Bad", "bad.com"], ["Good", "good.com"])
    assert run(sheet)["stats"]["judged"] == 2
    bad = next(s for s in db.signals_for("bad.com") if s["source"] == "website")
    assert bad["status"] == "failed" and "ERR_CONNECTION_RESET" in bad["error"]
    assert [r["Confidence"] for r in table(sheet)] == ["60%", "75%"]


def test_an_unexpected_crash_is_contained_then_parked(database, world, make_sheet):
    def explode(user):
        if "bad.com" in user:
            raise ZeroDivisionError("bug")
        return ok(user)
    ok, world["llm"] = world["llm"], explode
    sheet = make_sheet(["Bad", "bad.com"], ["Good", "good.com"])
    assert run(sheet)["stats"] == {"judged": 1, "waiting": 0, "failed": 1, "synced": 1}
    for _ in range(3):
        db.set_company("bad.com", next_attempt_at=0)
        run(sheet)
    assert table(sheet)[0]["Status"].startswith("failed: type")
    assert not pipeline.has_work(sheet)


def test_llm_quota_keeps_signals_and_retries_later(database, world, make_sheet):
    def quota(user):
        raise judge.JudgeUnavailable("429")
    ok, world["llm"] = world["llm"], quota
    sheet = make_sheet(["Acme", "acme.com"])
    assert run(sheet)["stats"]["waiting"] == 1
    assert "waiting" in table(sheet)[0]["Status"]
    world["llm"] = ok
    db.set_company("acme.com", next_attempt_at=0)
    assert run(sheet)["stats"]["judged"] == 1
    assert world["calls"] == ["acme.com"]  # the site was not visited twice


def test_a_verdict_survives_a_sheet_outage(database, world, make_sheet, monkeypatch):
    sheet = make_sheet(["Acme", "acme.com"])
    real = pipeline.sheet_fields
    monkeypatch.setattr(pipeline, "sheet_fields", lambda *a: 1 / 0)
    assert run(sheet)["status"] == "failed" and count(db.verdicts) == 1
    monkeypatch.setattr(pipeline, "sheet_fields", real)
    assert pipeline.has_work(sheet)
    assert run(sheet)["stats"]["synced"] == 1
    assert table(sheet)[0]["Fit"] == "strong fit" and world["calls"] == ["acme.com"]


def test_rows_added_or_moved_mid_run_are_handled(database, world, make_sheet):
    sheet = make_sheet(["Acme", "acme.com"])
    ok = world["llm"]

    def judge_while_someone_edits(user):
        if "acme.com" in user:
            grid = sheet.grid()
            sheet.path.write_text("")
            sheet.write([(r, c, v) for r, line in enumerate([grid[0], ["New", "new.com"], *grid[1:]])
                         for c, v in enumerate(line)])
        return ok(user)
    world["llm"] = judge_while_someone_edits
    assert run(sheet)["stats"]["judged"] == 2
    assert [(r["Company"], r["Status"]) for r in table(sheet)] == [("New", "done"), ("Acme", "done")]


def test_typing_rerun_forces_a_fresh_look(database, world, make_sheet):
    sheet = make_sheet(["Acme", "acme.com"])
    run(sheet)
    sheet.write([(1, sheet.grid()[0].index("Status"), "rerun")])
    assert pipeline.has_work(sheet)
    run(sheet)
    assert world["calls"] == ["acme.com"] * 2
    assert count(db.verdicts) == 2 and count(db.signals) == 4 and table(sheet)[0]["Status"] == "done"


def test_a_duplicate_of_a_judged_company_is_filled_without_a_new_judgment(database, world, make_sheet):
    sheet = make_sheet(["Acme", "acme.com"])
    run(sheet)
    sheet.write([(2, 0, "Acme again"), (2, 1, "acme.com")])
    assert pipeline.has_work(sheet)
    run(sheet)
    assert table(sheet)[1]["Fit"] == "strong fit" and count(db.verdicts) == 1


def test_name_without_website(database, world, make_sheet, monkeypatch):
    monkeypatch.setattr(pipeline.resolve, "find_website",
                        lambda n: "https://known.com" if n == "Known" else None)
    sheet = make_sheet(["Known", ""], ["Mystery", ""])
    run(sheet)
    known, mystery = table(sheet)
    assert known["Website"] == "https://known.com" and known["Status"] == "done"
    assert mystery["Status"].startswith("needs a website")


def test_only_one_run_at_a_time(database, world, make_sheet):
    sheet = make_sheet(["Acme", "acme.com"])
    assert db.acquire("someone-else")
    assert "skipped" in run(sheet)["stats"]
    db.release("someone-else")
    assert run(sheet)["stats"]["judged"] == 1
