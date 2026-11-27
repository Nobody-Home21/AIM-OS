"""HF20 admission regressions: no credentials or real network required."""
import asyncio
import pytest
from aim_mesh.adaptive_fabric_v56 import ReservationPool, GIB


def worker(name, memory=8 * GIB, *, approved=True, state='online'):
    return {'node_id': name, 'role': 'worker', 'approved': approved,
            'state': state, 'score': 10,
            'activity': {'memory': {'available_bytes': memory}},
            'compute': {'reservation_protocol': 'v56-request-owned-shards'}}


def run(coro):
    return asyncio.run(coro)


def test_idle_worker_admitted_and_released():
    async def scenario():
        pool = ReservationPool()
        a = worker('a')
        leader, peers = await pool.acquire('r1', [a], GIB)
        assert leader is a and peers == []
        assert pool.snapshot()['owners'] == {'a': 'r1'}
        await pool.release('r1')
        assert not pool.owners
    run(scenario())


def test_busy_capable_worker_not_bypassed_by_weak_idle():
    async def scenario():
        pool = ReservationPool()
        strong, weak = worker('a', 32*GIB), worker('b', GIB)
        await pool.acquire('r1', [strong], 10*GIB)
        with pytest.raises(TimeoutError, match='capable-workers-reserved'):
            await pool.acquire('r2', [strong, weak], 10*GIB, timeout=.02)
        assert pool.owners == {'a':'r1'}
        assert pool.snapshot()['last_timeout']['reason'] == 'capable-workers-reserved'
    run(scenario())


def test_refresh_from_insufficient_to_sufficient_without_release():
    async def scenario():
        pool = ReservationPool()
        strong = worker('a', 32*GIB)
        weak = worker('b', GIB)
        await pool.acquire('r1', [strong], 10*GIB)
        refreshed = []
        async def refresh():
            refreshed.append(True)
            return [strong, worker('b', 32*GIB)]
        leader, _ = await pool.acquire('r2', [strong, weak], 10*GIB,
                                       timeout=1, refresh=refresh, refresh_interval=.01)
        assert leader['node_id'] == 'b' and refreshed
        await pool.release('r2')
        assert pool.owners == {'a':'r1'}
    run(scenario())


def test_cancel_waiter_leaves_owner_intact():
    async def scenario():
        pool = ReservationPool()
        w = worker('a')
        await pool.acquire('r1', [w], GIB)
        task = asyncio.create_task(pool.acquire('r2', [w], GIB, timeout=30))
        await asyncio.sleep(.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert pool.waiters == 0 and pool.owners == {'a':'r1'}
        await pool.release('r1')
    run(scenario())


def test_advisory_fallback_and_explicit_role_gates():
    async def scenario():
        pool = ReservationPool()
        a = worker('a', 0)
        lead, peers = await pool.acquire('r1', [a], 99*GIB, timeout=.01)
        assert lead is a and not peers
        await pool.release('r1')
        with pytest.raises(TimeoutError, match='no-eligible-workers'):
            await pool.acquire('r2', [worker('b', approved=False)], GIB, timeout=.01)
        with pytest.raises(TimeoutError, match='no-eligible-workers'):
            await pool.acquire('r3', [worker('c', state='offline')], GIB, timeout=.01)
    run(scenario())


def test_duplicate_request_rejected():
    async def scenario():
        pool = ReservationPool()
        a = worker('a')
        await pool.acquire('r1', [a], GIB)
        with pytest.raises(ValueError, match='already active'):
            await pool.acquire('r1', [a], GIB)
        assert pool.owners == {'a':'r1'}
    run(scenario())
