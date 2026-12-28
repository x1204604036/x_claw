/* markdown-it is served locally. Raw HTML stays text, including event handlers. */
(() => {
  const markdown = window.markdownit?.({html: false, breaks: true, linkify: false});
  window.renderChatMessage = (node, role, content) => {
    const text = String(content ?? '');
    if (role !== 'assistant' || !markdown) {
      node.textContent = text;
      return;
    }
    node.innerHTML = markdown.render(text);
    for (const link of node.querySelectorAll('a')) {
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
    }
    for (const image of node.querySelectorAll('img')) {
      image.loading = 'lazy';
      image.referrerPolicy = 'no-referrer';
    }
  };
})();
