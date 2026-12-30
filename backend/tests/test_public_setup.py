from zoneinfo import ZoneInfo

from backend.app.discovery import Posting, Preferences, assess
from backend.app.setup_local import configured_zone, initialize_search
from examples.daily_report import demo


def test_setup_can_repeat_without_replacing_documents_or_soliciting_new_answers(tmp_path, monkeypatch):
    answers = iter(["QA Engineer", "", "Berlin", "", "Europe/Berlin"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    private = tmp_path / "private"
    initialize_search(private)
    resume = private / "master-resume.txt"
    resume.write_text("Synthetic source.")
    assert initialize_search(private)["timezone"] == "Europe/Berlin"
    assert configured_zone(private) == ZoneInfo("Europe/Berlin")
    assert resume.read_text() == "Synthetic source."
    prefs = Preferences.model_validate_json((private / "preferences.json").read_bytes())
    posting = Posting(title="QA Engineer", company="Example Studio", external_id=1,
                      source_url="https://example.test/1", workplace="hybrid", location="Berlin",
                      employment=["Full Time"], currency="", period="")
    assert assess(posting, prefs)["relevant"]
    assert not assess(posting.model_copy(update={"location": "Toronto"}), prefs)["relevant"]


def test_quickstart_ranks_with_both_sources_and_explains_gaps():
    result = demo()
    assert (result["total_discovered"], result["duplicates_removed"], result["relevant_jobs_identified"]) == (3, 1, 1)
    fit = result["assessments"][0]["experience_fit"]
    assert fit["verdict"] == "APPLY"
    assert [r["ref"] for r in fit["requirements"]] == ["master:1", "evidence:1", None]
