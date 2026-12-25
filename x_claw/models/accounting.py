"""Atomic admission and settlement for all chat-completion model requests."""
import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR


SCHEMA = """
CREATE TABLE IF NOT EXISTS model_usage (
 id TEXT PRIMARY KEY, run_id TEXT, model TEXT NOT NULL, day TEXT NOT NULL,
 status TEXT NOT NULL, input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL,
 charged_tokens INTEGER NOT NULL, cost_units INTEGER, finish_reason TEXT, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_model_usage_run ON model_usage(run_id);
CREATE INDEX IF NOT EXISTS idx_model_usage_day ON model_usage(day);
CREATE TABLE IF NOT EXISTS schema_versions (version INTEGER PRIMARY KEY, applied_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS accounting_config (singleton INTEGER PRIMARY KEY CHECK(singleton=1), currency TEXT NOT NULL);
"""


class BudgetExceeded(Exception):
    pass


def cost_units(config, inp, out):
    if config.input_cost_per_million is None or config.output_cost_per_million is None:
        return None
    value = (Decimal(str(config.input_cost_per_million))*inp + Decimal(str(config.output_cost_per_million))*out)*1000
    if value > 2**63-1:
        raise BudgetExceeded('Configured model cost exceeds accounting capacity')
    return int(value.to_integral_value(rounding=ROUND_CEILING))


def limit_units(value):
    return int((Decimal(str(value))*1_000_000_000).to_integral_value(rounding=ROUND_FLOOR))


class Accounting:
    def __init__(self, store, settings):
        self.store, self.settings = store, settings

    async def reserve(self, model, run_id):
        config = self.settings.models[model]
        # Reserve the configured full context ceiling, not a tokenizer guess.
        tokens = config.context_window_tokens
        cost = cost_units(config, tokens-config.max_output_tokens, config.max_output_tokens)
        day = datetime.now(timezone.utc).strftime('%Y-%m-%d')
        call_id = uuid.uuid4().hex
        def reserve(db):
            db.execute('BEGIN IMMEDIATE')
            db.execute('INSERT OR IGNORE INTO accounting_config VALUES (1,?)', (self.settings.cost_currency,))
            if db.execute('SELECT currency FROM accounting_config WHERE singleton=1').fetchone()[0] != self.settings.cost_currency:
                raise BudgetExceeded('Accounting currency differs from persisted ledger currency')
            totals = db.execute('SELECT COALESCE(SUM(charged_tokens),0),COALESCE(SUM(cost_units),0),COUNT(*),COALESCE(SUM(cost_units IS NULL),0) FROM model_usage WHERE run_id=?', (run_id,)).fetchone()
            daily = db.execute('SELECT COALESCE(SUM(cost_units),0),COALESCE(SUM(cost_units IS NULL),0) FROM model_usage WHERE day=?', (day,)).fetchone()
            limits = self.settings
            if run_id and ((limits.max_run_tokens and totals[0]+tokens > limits.max_run_tokens) or
                (limits.max_run_model_calls and totals[2]+1 > limits.max_run_model_calls) or
                (limits.max_run_cost and (cost is None or totals[3] or totals[1]+cost > limit_units(limits.max_run_cost)))):
                raise BudgetExceeded('Run model budget exhausted')
            if limits.max_daily_cost and (cost is None or daily[1] or daily[0]+cost > limit_units(limits.max_daily_cost)):
                raise BudgetExceeded('Daily model cost budget exhausted')
            db.execute('INSERT INTO model_usage (id,run_id,model,day,status,input_tokens,output_tokens,charged_tokens,cost_units,finish_reason,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                (call_id, run_id, model, day, 'reserved', tokens-config.max_output_tokens,
                 config.max_output_tokens, tokens, cost, None, time.time()))
        await self.store._call(reserve)
        return call_id

    async def settle(self, call_id, model, data):
        usage = data.get('usage') if isinstance(data, dict) else None
        valid = isinstance(usage, dict) and all(type(usage.get(k)) is int and 0 <= usage[k] <= 10**12 for k in ('prompt_tokens', 'completion_tokens'))
        finish = None
        try:
            finish = data['choices'][0].get('finish_reason')
        except (KeyError, TypeError, IndexError):
            pass
        if not valid:
            await self.store._call(lambda db: db.execute("UPDATE model_usage SET status='estimated',finish_reason=? WHERE id=?", (finish, call_id)))
            return
        config = self.settings.models[model]
        inp, out = usage['prompt_tokens'], usage['completion_tokens']
        cost = cost_units(config, inp, out)
        await self.store._call(lambda db: db.execute(
            "UPDATE model_usage SET status='measured',input_tokens=?,output_tokens=?,charged_tokens=?,cost_units=?,finish_reason=? WHERE id=?",
            (inp, out, inp+out, cost, finish, call_id)))

    async def unknown(self, call_id):
        await self.store._call(lambda db: db.execute("UPDATE model_usage SET status='unknown' WHERE id=? AND status='reserved'", (call_id,)))

    async def summary(self, run_id=None):
        def read(db):
            where, values = (' WHERE run_id=?', (run_id,)) if run_id else ('', ())
            row = db.execute('SELECT COUNT(*),COALESCE(SUM(charged_tokens),0),SUM(cost_units),SUM(status=\'measured\'),SUM(cost_units IS NULL) FROM model_usage'+where, values).fetchone()
            currency = db.execute('SELECT currency FROM accounting_config WHERE singleton=1').fetchone()
            return {'model_calls': row[0], 'charged_tokens': row[1], 'cost': row[2]/1_000_000_000 if row[2] is not None else None,
                    'measured_calls': row[3] or 0, 'unpriced_calls': row[4] or 0,
                    'currency': currency[0] if currency else self.settings.cost_currency, 'includes_reservations': (row[3] or 0) < row[0]}
        return await self.store._call(read)
