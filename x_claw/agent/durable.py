"""Checkpointed ReAct execution; trace previews are separate from exact state."""
import asyncio
import json

from x_claw.observability.tracing import model_scope, safe_arguments


async def run_durable(agent, runtime, model, messages, *, context, model_config,
                      history_groups, memories, skills, persona, trace, tracer, acceptance=None):
    from x_claw.agent.react import AgentError
    from x_claw.agent.reflection import ReflectionGate
    state = await runtime.load()
    if state is None:
        state = dict(model=model, conversation=messages[:], groups=history_groups or [],
                     memories=memories, skills=skills, persona=persona, step=0,
                     pending=None, next_call=0, tool_events=[], recalled_skills={},
                     reflection=ReflectionGate.blank_state(), acceptance=acceptance or {})
        await runtime.save(state)
    state.setdefault('reflection', ReflectionGate.blank_state())
    async def record(event, payload):
        if trace:
            await trace(state['step'], event, payload)
    try:
        async with asyncio.timeout(agent.timeout_seconds):
            while True:
                await runtime.check_control()
                if 'result' in state:
                    from x_claw.agent.acceptance import verify
                    report = verify(state.get('acceptance', {}), state['result']['content'], context.settings.tool_root,
                        finish_reason=state.get('finish_reason'), protected_paths=[context.settings.persona_root])
                    state['result']['acceptance'] = report
                    state['result']['task_status'] = 'succeeded' if report['passed'] else 'partial' if state['tool_events'] or state['result']['content'] else 'failed'
                    await runtime.save(state)
                    return state['result']
                if state['pending'] is None:
                    if state['step'] >= agent.max_steps:
                        raise AgentError(f'Maximum model steps reached ({agent.max_steps})')
                    diagnostics, skill_diagnostics, budget_diagnostics = {}, {}, {}
                    fitted, groups = context.fit(state['groups'], state['conversation'], agent.tools.schemas,
                        model_config, memories=state['memories'], skills=state['skills'],
                        persona=state['persona'], memory_diagnostics=diagnostics, skill_diagnostics=skill_diagnostics, budget_diagnostics=budget_diagnostics)
                    state['groups'] = groups
                    await record('context_budget', budget_diagnostics)
                    await record('memory_selection', diagnostics)
                    await record('skill_selection', skill_diagnostics)
                    await record('model_request', fitted)
                    step_id = await tracer.start('model', model, {'messages': fitted}) if tracer else None
                    try:
                        if tracer:
                            with model_scope(runtime.run_id, step_id):
                                answer = await agent.models.chat(model, fitted, agent.tools.schemas)
                        else:
                            answer = await agent.models.chat(model, fitted, agent.tools.schemas)
                    except BaseException as exc:
                        if tracer:
                            await tracer.finish(step_id, 'failed', error=exc)
                        raise
                    if tracer:
                        await tracer.finish(step_id, 'succeeded', {'message': answer, 'metadata': getattr(answer, 'metadata', {})})
                    state['step'] += 1
                    await record('model_response', {'message': answer})
                    if not answer.get('tool_calls'):
                        if not isinstance(answer.get('content'), str) or not answer['content'].strip():
                            await record('model_retry', {'reason': 'empty_response'})
                            await runtime.save(state)
                            continue
                        state['finish_reason'] = getattr(answer, 'metadata', {}).get('finish_reason')
                        state['result'] = {'content': answer.get('content') or '', 'steps': state['step'],
                            'tool_calls': state['tool_events'], 'recalled_skills': list(state['recalled_skills'].values())}
                        from x_claw.agent.acceptance import verify
                        report = verify(state.get('acceptance', {}), state['result']['content'], context.settings.tool_root,
                            finish_reason=getattr(answer, 'metadata', {}).get('finish_reason'),
                            protected_paths=[context.settings.persona_root])
                        state['result']['acceptance'] = report
                        state['result']['task_status'] = 'succeeded' if report['passed'] else 'partial' if state['tool_events'] or state['result']['content'] else 'failed'
                        await record('acceptance', report)
                        await runtime.save(state)
                        return state['result']
                    state['pending'] = answer['tool_calls']
                    state['next_call'] = 0
                    state['step_events'] = []
                    state['conversation'].append({'role': 'assistant', 'content': answer.get('content'), 'tool_calls': answer['tool_calls']})
                    await runtime.save(state)
                for index in range(state['next_call'], len(state['pending'])):
                    await runtime.check_control()
                    call = state['pending'][index]
                    function = call.get('function') or {}
                    name, arguments = function.get('name', ''), function.get('arguments', '{}')
                    step_id = await tracer.start('tool', name, {'arguments': safe_arguments(arguments)}) if tracer else None
                    try:
                        result = await runtime.execute(f"{state['step']}:{index}", name, arguments)
                    except BaseException as exc:
                        if tracer:
                            await tracer.finish(step_id, 'failed', error=exc)
                        raise
                    parsed = json.loads(result)
                    failed = isinstance(parsed, dict) and 'error' in parsed
                    if tracer:
                        await tracer.finish(step_id, 'failed' if failed else 'succeeded', {'result': result})
                    await record('tool_result', {'name': name, 'arguments': safe_arguments(arguments), 'result': result})
                    if name == 'load_skill' and not failed:
                        state['recalled_skills'][parsed['id']] = {k: parsed[k] for k in ('id', 'name', 'version')}
                    state['conversation'].append({'role': 'tool', 'tool_call_id': call.get('id', ''), 'content': result})
                    state['tool_events'].append({'name': name, 'arguments': safe_arguments(arguments), 'result': result, 'status': 'failed' if failed else 'succeeded'})
                    try:
                        step_args = json.loads(arguments) if isinstance(arguments, str) else arguments
                    except (ValueError, TypeError):
                        step_args = {}
                    state.setdefault('step_events', []).append({'name': name, 'arguments': step_args if isinstance(step_args, dict) else {}, 'result': result})
                    state['next_call'] = index + 1
                    await runtime.save(state)
                hint = agent.gate.step(state['reflection'], state.get('step_events') or [])
                state['step_events'] = []
                if hint:
                    state['conversation'].append({'role': 'user', 'content': hint})
                    await record('reflection', {'hint': hint, 'state': dict(state['reflection'])})
                state['pending'] = None
                await runtime.save(state)
    except TimeoutError as exc:
        raise AgentError(f'Agent timed out after {agent.timeout_seconds:g} seconds') from exc
