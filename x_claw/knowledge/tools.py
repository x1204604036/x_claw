"""One import/search interface for chat and the management page."""
from x_claw.tools.registry import ToolDefinition, ToolRejected


def register_knowledge_tools(registry, service):
    base = {'type': 'string'}

    async def import_url(url, knowledge_base_id='default'):
        try:
            job = await service.import_url(url, knowledge_base_id)
        except ValueError as exc:
            raise ToolRejected(str(exc)) from exc
        return {k: job[k] for k in ('id', 'status', 'url', 'warning')}

    async def status(job_id):
        job = await service.store.job(job_id)
        if job is None:
            raise ValueError('Import job not found')
        return {k: v for k, v in job.items() if k != 'error' or v}

    async def read(document_id, version_id=None, ordinal=None):
        # Tool reads are bounded to a chunk; full source is available in the UI.
        result = await service.store.read(document_id, version_id, 0 if ordinal is None else ordinal)
        if result is None:
            raise ValueError('Document version or chunk not found')
        return {k: result[k] for k in ('document_id', 'id', 'ordinal', 'section', 'title', 'content', 'fetched_url', 'url')}

    def register(name, description, properties, required, handler, read_only=True):
        registry.register(ToolDefinition(name, description, {'type': 'object', 'properties': properties, 'required': required}, handler, read_only))

    register('knowledge_list_bases', '列出知识库。默认 ID: default。', {}, [], service.store.bases)
    register('knowledge_import_url', '明确要求保存时异步导入链接。',
             {'url': {'type': 'string'}, 'knowledge_base_id': base}, ['url'], import_url, False)
    register('knowledge_import_status', '查询导入任务。',
             {'job_id': {'type': 'string'}}, ['job_id'], status)
    register('knowledge_search', '检索知识库正文和来源。',
             {'query': {'type': 'string'}, 'knowledge_base_id': base,
              'limit': {'type': 'integer', 'minimum': 1, 'maximum': 10}}, ['query'], service.search)
    register('knowledge_read', '读取文档版本/块，序号从 0 开始。',
             {'document_id': {'type': 'string'}, 'version_id': {'type': 'string'},
              'ordinal': {'type': 'integer', 'minimum': 0}}, ['document_id'], read)
