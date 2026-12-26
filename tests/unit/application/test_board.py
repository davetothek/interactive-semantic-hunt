"""Test the state of each index, and what each listener gets of it."""

import threading
from collections.abc import Callable
from pathlib import Path

from ish.application.board import Board, Listener
from ish.application.ports.daemon import Phase, TreeState

TREE = Path("/p/one")
OTHER = Path("/p/two")

# Only a test that fails waits this long.
DEADLINE = 30.0


def reading(done: int, tree: Path = TREE) -> TreeState:
    """Return the state of a round that read *done* files."""
    return TreeState(tree, Phase.REFRESHING, stage="read", done=done, total=9)


def taken_on_a_thread(listener: Listener, act: Callable[[], None]) -> list[TreeState]:
    """Call *act* while another thread waits in ``take()``. Return what it took."""
    waits = threading.Event()
    taken: list[TreeState] = []
    wait_for = listener._arrived.wait_for

    def seen(predicate: Callable[[], object], timeout: float | None = None) -> object:
        # The thread holds the lock here, and gives it back only as it waits.
        waits.set()
        return wait_for(predicate, timeout)

    listener._arrived.wait_for = seen
    thread = threading.Thread(target=lambda: taken.extend(listener.take()), daemon=True)
    thread.start()
    assert waits.wait(DEADLINE)
    act()
    thread.join(DEADLINE)
    assert not thread.is_alive()
    return taken


class TestStates:
    """Verify what the board says of each index."""

    def test_an_index_with_no_state_is_idle(self) -> None:
        assert Board().states([TREE]) == [TreeState(TREE)]
        assert Board().states() == []

    def test_the_last_state_of_each_index_stays(self) -> None:
        board = Board()
        board.post(reading(1))
        board.post(reading(2, OTHER))
        board.post(reading(3))
        assert board.states() == [reading(3), reading(2, OTHER)]
        assert board.states([OTHER]) == [reading(2, OTHER)]


class TestListening:
    """Verify that a listener gets the states of the trees it follows."""

    def test_it_gets_the_state_now_and_each_later_one(self) -> None:
        board = Board()
        board.post(reading(1))
        with board.listen() as listener:
            assert listener.follow([TREE, OTHER]) == [reading(1), TreeState(OTHER)]
            assert listener.take(0) == []
            board.post(reading(2))
            assert listener.take(0) == [reading(2)]
            assert listener.take(0) == []

    def test_it_gets_no_state_of_another_tree(self) -> None:
        board = Board()
        with board.listen() as listener:
            listener.follow([TREE])
            board.post(reading(1, OTHER))
            assert listener.take(0) == []

    def test_a_tree_it_follows_no_more_gives_nothing(self) -> None:
        board = Board()
        with board.listen() as listener:
            listener.follow([TREE, OTHER])
            board.post(reading(1))
            board.post(reading(1, OTHER))
            listener.unfollow([TREE])
            board.post(reading(2))
            assert listener.take(0) == [reading(1, OTHER)]

    def test_a_state_wakes_a_listener_that_waits(self) -> None:
        board = Board()
        with board.listen() as listener:
            listener.follow([TREE])
            taken = taken_on_a_thread(listener, lambda: board.post(reading(1)))
        assert taken == [reading(1)]


class TestASlowListener:
    """Verify that a listener that does not read holds nobody."""

    def test_it_gets_the_last_state_of_each_tree(self) -> None:
        board = Board()
        with board.listen() as slow:
            slow.follow([TREE, OTHER])
            for done in range(1000):
                board.post(reading(done))
            board.post(reading(5, OTHER))
            assert slow.take(0) == [reading(999), reading(5, OTHER)]

    def test_the_board_and_another_listener_go_on_while_it_writes(self) -> None:
        board = Board()
        writes, reads_again = threading.Event(), threading.Event()
        later: list[TreeState] = []

        def write_slowly(slow: Listener) -> None:
            slow.take()
            writes.set()
            assert reads_again.wait(DEADLINE)
            later.extend(slow.take(0))

        with board.listen() as slow, board.listen() as quick:
            slow.follow([TREE])
            quick.follow([TREE])
            thread = threading.Thread(target=write_slowly, args=(slow,), daemon=True)
            thread.start()
            board.post(reading(1))
            assert writes.wait(DEADLINE)
            for done in (2, 3):
                board.post(reading(done))
                assert quick.take(0) == [reading(done)]
            reads_again.set()
            thread.join(DEADLINE)
        assert later == [reading(3)]


class TestAListenerThatGoes:
    """Verify that a listener leaves nothing behind."""

    def test_the_board_forgets_it(self) -> None:
        board = Board()
        with board.listen() as listener:
            listener.follow([TREE])
            board.post(reading(1))
            assert not listener.closed
        assert listener.closed
        assert board._listeners == set()
        board.post(reading(2))
        assert listener.take() == []

    def test_a_thread_that_waits_for_it_ends(self) -> None:
        listener = Board().listen()
        assert taken_on_a_thread(listener, listener.close) == []
        assert listener.closed

    def test_a_second_close_does_nothing(self) -> None:
        listener = Board().listen()
        listener.close()
        listener.close()
        assert listener.closed
