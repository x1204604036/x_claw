"""Offline wiring checks; only --mode live measures a real model."""
import asyncio
from pathlib import Path
from evals.cases import validate_case, load_cases
from evals.runner import run_case


async def check_persona_evals():
    case = {
        'id': 'persona-regression', 'target': 'persona', 'input': '我叫Hunter',
        'expect': {'persona': True},
        'steps': [
            {'type': 'chat', 'input': '我叫Hunter',
             'expect': {'fields': {'user': {'preferred_name': 'Hunter'}}}},
            {'type': 'chat', 'new_session': True, 'input': '我叫什么名字',
             'expect': {'response_contains': ['Hunter'], 'injected': {'user': {'preferred_name': 'Hunter'}}}},
        ],
        'model_responses': [
            {'content': '你好，Hunter'},
            {'content': '{"changes":[{"document":"user","field":"preferred_name","operation":"set","value":"Hunter","evidence":"我叫Hunter"}],"memories":[]}'},
            {'content': '你叫Hunter'}, {'content': '{"changes":[],"memories":[]}'},
        ],
    }
    result = await run_case(case)
    assert result['passed'], result
    assert len(result['transcript']) == 2
    assert result['transcript'][1]['profile']['user']['preferred_name'] == 'Hunter'
    assert all('reasoning' not in call for call in result['model_evidence'])
    empty_first = {**case, 'model_responses': [{'content': ''}, *case['model_responses']]}
    result = await run_case(empty_first)
    assert result['passed'], 'an empty assistant response must retry so valid profile learning is not lost'
    wrong = {**case, 'model_responses': [*case['model_responses'][:2],
             {'content': '不知道你的名字'}, case['model_responses'][3]]}
    result = await run_case(wrong)
    assert not result['passed'], 'saved/injected data alone must not pass an incorrect model answer'
    assert any(c['name'].endswith('response_contains:Hunter') and not c['passed'] for c in result['checks'])
    missing = {**case, 'model_responses': [case['model_responses'][0],
               {'content': '{"changes":[],"memories":[]}'}, *case['model_responses'][2:]]}
    result = await run_case(missing)
    assert not result['passed'], 'an answer containing the name cannot hide failed persistence'
    assert any(':fields:user.preferred_name' in c['name'] and not c['passed'] for c in result['checks'])
    # A typo in the expectation must not turn a live regression into a pass.
    invalid = {**case, 'steps': [{'type': 'chat', 'input': '我叫什么', 'expect': {'response_contain': ['Hunter']}}]}
    try:
        validate_case(invalid, Path('invalid.json'))
    except ValueError:
        pass
    else:
        raise AssertionError('unknown persona expectation was silently ignored')
    assert load_cases(Path(__file__).resolve().parents[2] / 'evals/persona_cases')
    print('persona eval wiring: ok (mocked transport, not model performance)')


if __name__ == '__main__':
    asyncio.run(check_persona_evals())
