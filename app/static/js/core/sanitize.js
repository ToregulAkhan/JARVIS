// Shared sanitizer policy; DOMPurify must load before this module.
(function (root) {
  function sanitizeHtml(html) {
    // A maintained parser-based sanitizer handles encoded/control-character URLs.
    if (!window.DOMPurify) throw new Error("HTML sanitizer unavailable");
    return window.DOMPurify.sanitize(html, {
      ALLOWED_TAGS: ["p", "br", "strong", "b", "em", "i", "ul", "ol", "li", "blockquote", "pre", "code", "h1", "h2", "h3", "h4", "table", "thead", "tbody", "tr", "th", "td", "a", "hr"],
      ALLOWED_ATTR: ["href", "title", "colspan", "rowspan"],
      ALLOW_DATA_ATTR: false,
      ALLOWED_URI_REGEXP: /^(?:https?:|mailto:|#|\/)/i
    });
  }
  root.JARVIS.sanitizeHtml = sanitizeHtml;
})(window);
