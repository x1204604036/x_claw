/* Run in a browser after markdown-it.min.js and chat-markdown.js. */
(() => {
  const node = document.createElement('div');
  const check = (value, label) => { if (!value) throw new Error(label); };
  renderChatMessage(node, 'assistant', '# 标题\n\n**重点**\n\n- 第一项\n- 第二项\n\n```python\nprint("<hello>")\n```\n\n| 城市 | 气温 |\n| --- | --- |\n| 北京 | 5℃ |\n\n[来源](https://example.com/weather)');
  check(node.querySelector('h1')?.textContent === '标题', 'heading');
  check(node.querySelector('strong')?.textContent === '重点', 'bold');
  check(node.querySelectorAll('li').length === 2, 'list');
  check(node.querySelector('pre code')?.textContent.includes('print("<hello>")'), 'code');
  check(node.querySelectorAll('table tbody td').length === 2, 'table');
  const link = node.querySelector('a');
  check(link?.getAttribute('href') === 'https://example.com/weather', 'source link');
  check(link.target === '_blank' && link.rel.includes('noopener'), 'link isolation');
  renderChatMessage(node, 'assistant', '<script>window.markdownExecuted = true</script>\n<img src=x onerror="window.markdownExecuted=true">\n\n[unsafe](javascript:alert(1))\n\n[encoded](jav&#x61;script:alert(1))');
  check(!node.querySelector('script, img, [onerror]'), 'raw HTML disabled');
  check(!node.querySelector('a'), 'unsafe URL disabled');
  check(!window.markdownExecuted, 'no script execution');
  renderChatMessage(node, 'user', '**literal**\n<img src=x onerror=alert(1)>');
  check(!node.children.length && node.textContent.startsWith('**literal**'), 'user plain text');
  renderChatMessage(node, 'assistant', '');
  check(!node.children.length && node.textContent === '', 'empty response');
  document.body.dataset.testResult = 'passed';
})();
