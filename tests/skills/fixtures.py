"""Independent sample skill definitions."""
def listing_skill():
    return {
        "name": "list_directory", "description": "查看目录里的文件列表",
        "triggers": ["列出文件", "查看目录", "目录有什么"],
        "inputs": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
        "required_tools": ["list_files"],
        "instructions": ["从当前请求确定相对目录，缺少目录时询问用户。", "调用 list_files，按实际结果列出文件。"],
        "success_criteria": ["工具返回文件列表且目录符合本轮要求"],
        "fallback": "目录不存在时说明错误，不编造文件。",
    }
