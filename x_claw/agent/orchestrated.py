"""Shared bounded task runner for in-memory and checkpointed execution."""
import asyncio
import json
import time

from x_claw.agent.controller import TaskController, arguments
from x_claw.agent.task_state import blank_state
from x_claw.agent.planner import parse_plan, parse_review
from x_claw.context.builder import ContextTooLong
from x_claw.observability.tracing import model_scope, safe_arguments


async def run_task(agent, model, messages, *, context=None, model_config=None,
                   history_groups=None, memories=None, skills=None, persona=None,
                   trace=None, before_tool=None, tracer=None, runtime=None, acceptance=None):
    from x_claw.agent.react import AgentError
    controller = TaskController(agent.task)
    state = await runtime.load() if runtime else None
    if state is None:
        state = dict(model=model, conversation=messages[:], groups=history_groups or [],
                     memories=memories, skills=skills, persona=persona, step=0, pending=None,
                     next_call=0, tool_events=[], recalled_skills={}, acceptance=acceptance or {})
    if 'task' not in state:
        request = next((str(m.get('content', '')) for m in reversed(state['conversation']) if m.get('role') == 'user'), '')
        state['task'] = blank_state(request)
        # Upgrading legacy checkpoints must not erase the already spent search budget.
        for i, event in enumerate(state['tool_events']):
            controller.observe(state['task'], [dict(event, id=f'legacy:{i}')])
        if state['pending']:
            state['task']['phase'] = 'execute'
    task = state['task']
    task['available_tools'] = [s.get('function', {}).get('name') for s in agent.tools.schemas]
    elapsed_at_start = task.get('elapsed_seconds', 0)
    started = time.monotonic()
    remaining_time = max(.001, agent.timeout_seconds - elapsed_at_start)
    deadline = started + remaining_time

    async def save():
        task['elapsed_seconds'] = elapsed_at_start + time.monotonic() - started
        if runtime:
            await runtime.save(state)

    async def record(event, payload):
        if trace:
            await trace(state['step'], event, payload)

    async def finish(content, limited=False):
        limited = limited or any(g.get('required') and g.get('status') != 'resolved' for g in task['gaps'])
        result = dict(content=content, steps=state['step'], tool_calls=state['tool_events'],
                      recalled_skills=list(state['recalled_skills'].values()),
                      task=task, task_status='partial' if limited else 'succeeded')
        if runtime and context:
            from x_claw.agent.acceptance import verify
            report = verify(state.get('acceptance', {}), content, context.settings.tool_root,
                finish_reason=state.get('finish_reason'), protected_paths=[context.settings.persona_root])
            result['acceptance'] = report
            if not report['passed']:
                result['task_status'] = 'partial' if content or state['tool_events'] else 'failed'
            await record('acceptance', report)
        state['result'] = result
        await save()
        return result

    await save()
    try:
        async with asyncio.timeout(remaining_time):
            while True:
                if runtime:
                    await runtime.check_control()
                if 'result' in state:
                    if runtime and context:
                        return await finish(state['result']['content'], limited=state['result'].get('task_status') != 'succeeded')
                    return state['result']
                if state['pending'] is not None:
                    # An answered tool batch is always completed, including explicit blocked results.
                    for i in range(state['next_call'], len(state['pending'])):
                        if runtime:
                            await runtime.check_control()
                        elif before_tool:
                            await before_tool()
                        call = state['pending'][i]
                        function = call.get('function') or {}
                        name, raw = function.get('name', ''), function.get('arguments', '{}')
                        action = dict(name=name, arguments=raw)
                        decision = controller.before_action(task, action)
                        blocked = decision['decision'] != 'allow'
                        if blocked:
                            result = json.dumps({'error': decision['reason'], 'code': 'task_action_blocked'})
                            await record('action_blocked', dict(name=name, **decision))
                        else:
                            tool_id = await tracer.start('tool', name, {'arguments': safe_arguments(raw)}) if tracer else None
                            try:
                                result = await runtime.execute(f"{state['step']}:{i}", name, raw) if runtime else await agent.tools.execute(name, raw)
                            except BaseException as exc:
                                if tracer:
                                    await tracer.finish(tool_id, 'failed', error=exc)
                                raise
                            parsed = arguments(result)
                            if tracer:
                                await tracer.finish(tool_id, 'failed' if 'error' in parsed else 'succeeded', {'result': result})
                        event = dict(id=f"{state['step']}:{i}", name=name, arguments=arguments(raw), result=result, blocked=blocked)
                        controller.observe(task, [event])
                        parsed = arguments(result)
                        if name == 'load_skill' and 'error' not in parsed and all(k in parsed for k in ('id', 'name', 'version')):
                            state['recalled_skills'][parsed['id']] = {k: parsed[k] for k in ('id', 'name', 'version')}
                        state['tool_events'].append(dict(name=name, arguments=safe_arguments(raw), result=result,
                            status='blocked' if blocked else 'failed' if 'error' in parsed else 'succeeded'))
                        state['conversation'].append(dict(role='tool', tool_call_id=call.get('id', ''), content=result))
                        state['next_call'] = i + 1
                        await record('tool_result', event)
                        await save()
                    state['pending'] = None
                    await save()
                    continue

                remaining = agent.max_steps - state['step']
                if remaining <= 0:
                    return await finish(controller.fallback(task), limited=True)
                if remaining == 1 or deadline - time.monotonic() < min(10, agent.timeout_seconds * .2):
                    controller.finalize(task, task['stop_reason'] or 'execution_budget')
                phase = task['phase']
                if phase == 'execute' and task['review_due'] and (task['search_calls'] >= 2 or task['stale_rounds']):
                    task['phase'] = phase = 'review'
                schemas = agent.tools.schemas if phase == 'execute' else []
                conversation = state['conversation'][:]
                task_context = controller.context_view(task)
                if phase in {'plan', 'review'}:
                    prompt_name = 'task_plan' if phase == 'plan' else 'task_review'
                    # The protocol marker is first so structured-model adapters can route correctly.
                    prefix = agent.prompts.render(prompt_name)
                else:
                    prefix = ''
                if context and model_config:
                    budgets, memory_diag, skill_diag = {}, {}, {}
                    try:
                        fitted, state['groups'] = context.fit(state['groups'], conversation, schemas, model_config,
                            memories=state['memories'], skills=state['skills'], persona=state['persona'],
                            budget_diagnostics=budgets, memory_diagnostics=memory_diag, skill_diagnostics=skill_diag,
                            task_context=task_context, task_instruction=prefix)
                    except ContextTooLong:
                        await record('context_budget', budgets)
                        if phase != 'execute':
                            raise
                        # Assess existing results without callable schemas, or
                        # finalize if even the first execution cannot fit. Never
                        # increase budgets or bypass schema validation.
                        if task['review_due'] and state['tool_events']:
                            task['phase'] = 'review'
                        else:
                            controller.finalize(task, 'context_budget')
                        await record('task_budget_transition', {'phase': task['phase']})
                        await save()
                        continue
                    await record('context_budget', budgets)
                else:
                    fitted = [dict(role='system', content=prefix + '\n' + agent.prompts.render('system',
                        search_enabled='web_search' in agent.tools.catalog, knowledge_enabled='knowledge_search' in agent.tools.catalog, task_enabled=True) + '\n[任务状态]\n' + task_context), *conversation]
                if phase == 'finalize':
                    await record('finalize', {'reason': task['stop_reason']})
                # Reserve the step before the network call; recovery never gets free model calls.
                state['step'] += 1
                await save()
                await record('model_request', fitted)
                step_id = await tracer.start('model', model, {'messages': fitted, 'phase': phase}) if tracer else None
                try:
                    if tracer:
                        with model_scope(runtime.run_id if runtime else tracer.run_id, step_id):
                            answer = await agent.models.chat(model, fitted, schemas)
                    else:
                        answer = await agent.models.chat(model, fitted, schemas)
                except BaseException as exc:
                    if tracer:
                        await tracer.finish(step_id, 'failed', error=exc)
                    raise
                if tracer:
                    await tracer.finish(step_id, 'succeeded', {'message': answer})
                await record('model_response', {'message': answer, 'phase': phase})
                state['finish_reason'] = getattr(answer, 'metadata', {}).get('finish_reason')
                if phase in {'plan', 'review'}:
                    counter = 'plan_attempts' if phase == 'plan' else 'review_attempts'
                    task[counter] += 1
                    try:
                        if answer.get('tool_calls'):
                            raise ValueError('tools forbidden in structured stage')
                        parsed = parse_plan(answer.get('content')) if phase == 'plan' else parse_review(answer.get('content'))
                        if phase == 'plan':
                            task.pop('structured_error', None)
                            task.update({k: parsed[k] for k in ('goal', 'deliverables', 'constraints', 'assumptions', 'gaps')})
                            for gap in task['gaps']:
                                gap.update(status='open', evidence_ids=[])
                            task['phase'] = 'execute' if parsed['mode'] == 'execute' else 'finalize'
                            if parsed['mode'] == 'clarify':
                                task['stop_reason'] = 'clarify'
                            await record('task_plan', parsed)
                        else:
                            previous_replans = task['replans']
                            if not controller.apply_review(task, parsed):
                                raise ValueError('invalid evidence reference')
                            task[counter] = 0
                            task.pop('structured_error', None)
                            await record('gap_update', parsed)
                            if task['replans'] > previous_replans:
                                await record('replan', {'strategy': task.get('strategy'), 'count': task['replans']})
                            if task['phase'] == 'review':
                                task['phase'] = 'execute'
                            # Final text is generated again from reviewed gap statuses;
                            # never return a draft that review may have contradicted.
                            task.pop('candidate', None)
                    except ValueError:
                        task['structured_error'] = '上次结构化输出无效，请严格按规定 JSON 格式重新输出，证据ID必须存在。'
                        await record('task_validation_error', {'phase': phase})
                        if task[counter] >= 2:
                            if phase == 'plan':
                                task['phase'] = 'execute'
                            else:
                                controller.finalize(task, 'invalid_review')
                    await save()
                    continue
                calls = answer.get('tool_calls') or []
                if phase == 'finalize':
                    if calls or not str(answer.get('content') or '').strip():
                        return await finish(controller.fallback(task), limited=True)
                    return await finish(answer['content'], limited=task['stop_reason'] not in {'', 'finalize', 'clarify'})
                if not calls:
                    content = answer.get('content')
                    if not isinstance(content, str) or not content.strip():
                        continue
                    if task['gaps'] and (task['review_due'] or any(g.get('required') and g.get('status') == 'open' for g in task['gaps'])):
                        task.update(candidate=content, phase='review')
                        await save()
                        continue
                    return await finish(content)
                state['conversation'].append(dict(role='assistant', content=answer.get('content'), tool_calls=calls))
                state.update(pending=calls, next_call=0)
                await save()
    except TimeoutError as exc:
        await save()
        raise AgentError(f'Agent timed out after {agent.timeout_seconds:g} seconds') from exc
    except BaseException:
        await save()
        raise
