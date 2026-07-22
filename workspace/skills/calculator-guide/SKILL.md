---
name: calculator-guide
description: 使用 calculator 工具可靠地完成算术表达式计算，并核对最终结果
version: 0.1.0
required_tools:
  - calculator
keywords:
  - 计算
  - 算术
  - 表达式
  - calculator
---

# Calculator Guide

当用户要求计算算术表达式时：

1. 从用户输入中提取完整表达式，不自行心算复杂结果。
2. 调用 `calculator` 工具，并将表达式放入 `expression` 参数。
3. 如果工具失败，解释失败原因，不要编造结果。
4. 工具成功后，用简洁自然语言返回结果；必要时保留原表达式方便核对。
5. 不要尝试通过表达式执行函数、导入模块或访问文件。

