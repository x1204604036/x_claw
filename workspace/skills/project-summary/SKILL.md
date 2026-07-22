---
name: project-summary
description: 使用只读文件工具分析代码仓库，并生成带依据的结构化项目总结
version: 0.1.0
required_tools:
  - list_files
  - read_file
  - search_text
keywords:
  - 项目分析
  - 项目总结
  - 代码仓库
  - 架构
  - repository
---

# Project Summary

分析项目时遵循以下流程：

1. 先调用 `list_files` 查看根目录，不要假设项目结构。
2. 优先读取 README、依赖清单、入口文件和测试配置。
3. 使用 `search_text` 查找入口、核心类型或关键配置；只读取完成任务所需文件。
4. 每个重要结论尽量给出相对文件路径作为依据。
5. 无法从文件确认的内容必须标记为推测，不要编造实现细节。
6. 按“项目目标、技术栈、目录结构、核心流程、测试情况、风险与建议”输出。
7. 所有操作保持只读，不得修改项目文件或执行 Shell 命令。

