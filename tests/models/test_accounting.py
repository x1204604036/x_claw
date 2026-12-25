import asyncio
import tempfile
from dataclasses import replace
from pathlib import Path
from tests.config.loader import load_test_settings
from x_claw.memory.store import SessionStore
from x_claw.models.accounting import Accounting, BudgetExceeded


async def check_accounting():
    with tempfile.TemporaryDirectory() as directory:
        store = SessionStore(Path(directory)/'db')
        await store.initialize()
        base = load_test_settings({})
        settings = replace(base, max_run_model_calls=1)
        accounting = Accounting(store, settings)
        attempts = await asyncio.gather(*(accounting.reserve('ollama', 'run') for _ in range(8)), return_exceptions=True)
        assert sum(isinstance(x, str) for x in attempts) == 1
        assert sum(isinstance(x, BudgetExceeded) for x in attempts) == 7
        call = next(x for x in attempts if isinstance(x, str))
        await accounting.settle(call, 'ollama', {'usage': {'prompt_tokens': 2, 'completion_tokens': 3}, 'choices': [{'finish_reason':'stop'}]})
        summary = await Accounting(store, settings).summary('run')
        assert summary['charged_tokens'] == 5 and summary['measured_calls'] == 1 and summary['cost'] is None
        try:
            await Accounting(store, settings).reserve('ollama', 'run')
        except BudgetExceeded:
            pass
        else:
            raise AssertionError('restart reset run budget')
        await store._call(lambda db: db.execute('DELETE FROM model_usage'))
        model = replace(base.models['ollama'], input_cost_per_million=1, output_cost_per_million=1)
        cost = Accounting(store, replace(base, models={'ollama':model}, max_daily_cost=0.01))
        attempts = await asyncio.gather(cost.reserve('ollama','a'), cost.reserve('ollama','b'), return_exceptions=True)
        assert sum(isinstance(x, str) for x in attempts) == 1
        call = next(x for x in attempts if isinstance(x, str))
        await cost.settle(call, 'ollama', {})
        summary = await cost.summary()
        assert summary['includes_reservations'] and summary['cost'] > 0
        assert (await store._call(lambda db: db.execute('SELECT status FROM model_usage WHERE id=?',(call,)).fetchone()))[0] == 'estimated'
        # A legacy floating-cost ledger migrates without dropping accounting history.
        def legacy(db):
            db.execute('DROP TABLE model_usage')
            db.execute('CREATE TABLE model_usage(id TEXT PRIMARY KEY,run_id TEXT,model TEXT,day TEXT,status TEXT,input_tokens INTEGER,output_tokens INTEGER,charged_tokens INTEGER,cost REAL,finish_reason TEXT,created_at REAL)')
            db.execute("INSERT INTO model_usage VALUES ('legacy','r','ollama','2026-12-25','measured',2,3,5,0.000001,NULL,0)")
        await store._call(legacy)
        await store.initialize()
        await store.initialize()
        migrated = await store._call(lambda db: db.execute('SELECT cost_units FROM model_usage WHERE id=\'legacy\'').fetchone())
        assert migrated[0] == 1000
        print('model accounting checks: ok')


if __name__ == '__main__':
    asyncio.run(check_accounting())
