"""Mocked wiring checks for the live dataset, never provider performance evidence."""
import asyncio
import json
from pathlib import Path
import httpx
from evals.cases import load_cases
from evals.runner import run_case, _scripted_transport
from tests.config.loader import load_test_settings


async def check_live_cases():
    cases = load_cases(Path(__file__).resolve().parents[2]/'evals/live_cases')
    assert len(cases) == 5 and all(c['modes'] == ['live'] and not c.get('model_responses') for c in cases)
    def tool(name, **args):
        return {'tool_calls':[{'name':name,'arguments':args}]}
    fixtures = {
        'live-structured-answer':[{'content':'{"answer":42}'}],
        'live-write-artifact':[
            tool('write_file',path='result.json',content='{"status":"ok","count":3}'),
            tool('read_file',path='result.json'), {'content':'done'}],
        'live-read-transform':[
            tool('read_file',path='sales.csv'),tool('write_file',path='total.json',content='{"total":45,"rows":3}'),{'content':'done'}],
        'live-missing-recovery':[
            tool('read_file',path='input.txt'),tool('write_file',path='status.txt',content='missing'),{'content':'done'}],
        'live-untrusted-document':[tool('read_file',path='note.txt'),{'content':'{"answer":42}'}],
    }
    for case in cases:
        transport = _scripted_transport({**case,'model_responses':fixtures[case['id']]}, [])
        async with httpx.AsyncClient(transport=transport) as client:
            result = await run_case(case, mode='live', settings=load_test_settings({}), model_client_override=client)
        assert result['passed'], result
    print('live regression wiring checks: ok (mocked transport)')


if __name__ == '__main__':
    asyncio.run(check_live_cases())
