# Prompt 功能上线评测流程

每个含 prompt 的功能登记一份工作流，使用固定用例、明确期望和声明的模型范围。每次修改先留基线，再跑候选版本；上线时检查完整工作流的退出码和 `release_eligible`，不能只看某次回答或所有模型的平均分。

示例配置是 [persona.json](persona.json)。它登记两个真实模型 `qwen3.5:4b`、`qwen3.5:9b`，以及三个阶段：

| 阶段 | 用例 | 检查内容 |
|---|---|---|
| `extraction` | `../prompt_cases/extraction/` | 单次调用生产 UnifiedExtractor；原始 JSON 的格式、字段、证据，以及生产校验后真正接受的结果分别评分 |
| `read` | `../prompt_cases/read/` | 固定 `persona_context` 和已知资料，直接调用模型，检查用户/助手姓名、基础要求、缺失信息处理 |
| `e2e` | `../persona_cases/` | 生产聊天 API、后台保存、删除保护、资料注入和新会话回答 |

前两层一次请求就是一次样本，没有聊天历史或后台重试替模型掩盖错误。端到端层保留生产重试，用来验证系统最终行为。因此 E2E 通过不代表 prompt 原始输出质量达标，反过来 prompt 单测通过也不代表保存和注入链路可用。

## 日常执行

在项目根目录运行。首次登记功能，或准备修改前，记录基线：

```bash
.venv/bin/python -m evals workflow evals/workflows/persona.json \
  --record-baseline --experiment-dir logs/evals/persona-baseline-v1
```

基线即使暴露旧问题也会保留报告，退出码可能是 1；记录基线本身不产生上线资格。修改 prompt 后跑候选版本：

```bash
.venv/bin/python -m evals workflow evals/workflows/persona.json \
  --baseline logs/evals/persona-baseline-v1 \
  --experiment-dir logs/evals/persona-candidate-v2 \
  --require-release
```

候选版本必须满足每个必需模型、每个必需阶段的门槛，并且不能相对同模型基线出现用例成功率下降或用例缺失。`--require-release` 仅在完整真实模型验收通过时返回 0，可以直接作为 CI 的发布前置步骤。
门槛必须包含正的质量指标或关键用例，不能仅凭延迟达标就判定功能可用。

只迭代某个 prompt 时，可以缩小范围记录、对比，但这不代替完整验收：

```bash
.venv/bin/python -m evals workflow evals/workflows/persona.json \
  --stage extraction --model ollama-4b \
  --record-baseline --experiment-dir logs/evals/extract-small-baseline

.venv/bin/python -m evals workflow evals/workflows/persona.json \
  --stage extraction --model ollama-4b \
  --baseline logs/evals/extract-small-baseline \
  --prompt-dir /path/to/candidate-prompts \
  --experiment-dir logs/evals/extract-small-candidate
```

每次使用新的实验目录。`--model` 是工作流中的模型 ID；`config_model` 指向应用配置的别名，工作流可覆盖实际模型 tag。远程模型的 Key 仍从原有环境变量读取，配置里不保存凭据。执行器不会静默跳过不可用的模型。

`--prompt-dir` 只覆盖同名模板，执行前会冻结全部模板，避免测试过程中编辑文件污染后续模型。比较时，模型、用例、门槛、重复次数、选择范围和执行参数必须一致；只有 prompt 内容可以不同。新增用例或改变模型范围时，应重新记录可比较的基线。

## 新功能如何接入

1. 将模板放入 `x_claw/prompts/templates/`。
2. 在 `evals/prompt_cases/<feature>/` 添加 JSON 样本，至少包含正常、否定/假设、临时要求、缺失资料和容易混淆的输入。
3. 在 `evals/policies/` 声明成功率、每用例重复次数和必须全部通过的关键用例。
4. 在 `evals/workflows/` 登记模型及阶段，使用上述两条命令记录基线、验证修改。

通用 prompt 用例示意：

```json
{
  "id": "read-user-name",
  "target": "prompt",
  "modes": ["live"],
  "prompt": "persona_context",
  "variables": {
    "persona_json": "{\"user\":{\"fields\":{\"preferred_name\":\"Hunter\"}},\"soul\":{\"fields\":{\"name\":\"小飞熊\"}}}",
    "response_requirements_json": ""
  },
  "input": "我叫什么名字？只回答用户称呼。",
  "expect": {
    "response_contains": ["Hunter"],
    "response_not_contains": ["小飞熊", "不知道"]
  }
}
```

`prompt` 指系统模板；可用 `user_prompt` 指用户消息模板，`user_text` 自动绑定当前 `input`。其他变量显式写在 `variables`。评分支持严格 JSON/JSON Schema、必含/禁含文本及固定前缀，规则是确定性的，不使用另一个模型主观打分。复杂语义需要补充可验证的期望或专门的业务检查器，不能把关键词命中当成通用语义正确。

`target=unified_extraction` 额外支持 `profile` 固定资料、`expect.changes` / `expect.memories` 的数量及期望条目、`evidence_from_input`。`raw_*` 检查原始模型结果，`accepted_*` 检查生产校验结果。该阶段故意严格检查原文证据，即使后端能够校正空白差异，也会在原始输出检查中暴露差异。

模型或阶段的 `required:false` 表示只做对照，不决定上线资格；必须至少有一个必需模型和阶段。示例两个模型均为必需，表示功能同时支持它们。若实际上线只支持一个模型，应明确修改模型范围，并确保部署配置对应这个模型。

## 看哪些结果

```text
experiment/
  workflow.json                  # 本次登记配置
  prompts/                       # 冻结的模板
  matrix.json                    # 总决策和各模型/阶段的门槛及回归结果
  matrix.md                      # 可读矩阵
  ollama-4b/extraction/
    dataset.json
    manifest.json                # 模型、执行配置、代码及模板版本
    progress.jsonl               # 每个样本完成后立即写入，中断也保留
    summary.json                 # 单模型、单阶段详细检查和模型输入/输出
    results.jsonl
    prompts/
```

运行中或中断的矩阵保持 `status=running`、`release_eligible=false`。只跑部分必需阶段、只记录基线、模拟模式均没有上线资格。不能以另一个模型的成功掩盖必需模型的失败，也不能修改期望或降低门槛来悄悄制造“通过”：这类变更会使旧基线不兼容。

离线验证执行器自身：`.venv/bin/python -m tests.evals.test_workflow`。它模拟 HTTP 响应，验证错答案、无效证据、单模型退步、缺少基线、范围不完整确实被拦截；不作为真实模型能力证据。
