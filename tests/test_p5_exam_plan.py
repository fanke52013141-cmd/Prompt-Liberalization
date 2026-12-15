"""The pre-unsealing preview must match, not consume, family slots."""
from prompt_lib.db import get_db
from prompt_lib.runs import AcceptanceService
from .conftest import setup_project_with_data, fixture_batch_ids
from .test_exam_batches import locked
from .test_exam_families import bind


def test_preflight_is_read_only_and_matches_first_two_slots(client):
    data = setup_project_with_data(client, n=18, demo=True)
    db = get_db()
    run = locked(client, data)
    url = f"/workflow-api/v1/projects/{data['pid']}/exam-family"

    def preview(index, alpha, minimum):
        before = db._conn.total_changes
        for _ in range(2):
            response = client.get(url)
            assert response.status_code == 200
            assert response.json()["next_sequence"] == {
                "family_index": index, "alpha_threshold": alpha, "min_all_wins": minimum,
            }
        assert db._conn.total_changes == before

    preview(1, .025, 7)
    job = bind(data, run, fixture_batch_ids(db, data["pid"]))
    assert (job["family_index"], job["alpha_threshold"]) == (1, .025)
    preview(2, .0125, 8)
    AcceptanceService(db).cancel(run["id"])
    preview(2, .0125, 8)
