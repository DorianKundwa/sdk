from app import count_done


def test_count_done():
    tasks = [{"done": True}, {"done": False}, {"done": True}]
    assert count_done(tasks) == 2


def test_count_done_empty():
    assert count_done([]) == 0
