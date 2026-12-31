// Chat page: sends a question with fetch and renders the event stream as it arrives.
// Everything from the model or a document is inserted as text, never as HTML.
"use strict";

(() => {
  const root = document.getElementById("chat");
  if (!root) return;

  const log = document.getElementById("messages");
  const scroller = document.getElementById("message-scroll");
  const form = document.getElementById("composer");
  const input = document.getElementById("question");
  const sendButton = document.getElementById("send");
  const stopButton = document.getElementById("stop");
  const notice = document.getElementById("chat-notice");
  let conversationId = root.dataset.conversationId || null;
  let controller = null;

  /** Show a simple reply: citation labels stay out of the chat. */
  function plainAnswer(text) {
    return text.replace(/\s*\[\d+(?:\s*,\s*\d+)*\]/g, "").replace(/ +([.,;:!?])/g, "$1").trim();
  }

  function renderAnswer(container, text) {
    container.textContent = plainAnswer(text);
  }

  function addMessage(role, text) {
    document.getElementById("empty-chat")?.remove();
    const template = document.getElementById(`${role}-template`);
    log.append(template.content.cloneNode(true));
    const article = log.lastElementChild;
    article.querySelector("[data-content]").textContent = text;
    return article;
  }

  function scrollToEnd(force) {
    const distance = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight;
    // Do not pull the reader down while they are looking at something further up.
    if (force || distance < 120) scroller.scrollTop = scroller.scrollHeight;
  }

  /** Yield {name, data} records. Handles events and characters split across chunks. */
  async function* readEvents(response) {
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) return;
      buffer += value;
      let end;
      while ((end = buffer.indexOf("\n\n")) !== -1) {
        const record = buffer.slice(0, end);
        buffer = buffer.slice(end + 2);
        let name = "";
        let data = "";
        for (const line of record.split("\n")) {
          if (line.startsWith("event: ")) name = line.slice(7);
          else if (line.startsWith("data: ")) data += line.slice(6);
        }
        if (name) yield { name, data: JSON.parse(data) };
      }
    }
  }

  function setBusy(busy) {
    sendButton.hidden = busy;
    stopButton.hidden = !busy;
    log.setAttribute("aria-busy", String(busy));
  }

  function setState(article, text, isError) {
    const state = article.querySelector("[data-state]");
    state.textContent = text;
    state.hidden = !text;
    state.classList.toggle("text-critical", Boolean(isError));
  }

  function adoptConversation(meta) {
    if (conversationId === meta.conversation_id) return;
    conversationId = meta.conversation_id;
    root.dataset.conversationId = conversationId;
    window.history.replaceState(null, "", `/chat/${conversationId}`);
    document.getElementById("chat-title").textContent = meta.title;
    const url = `/api/conversations/${conversationId}`;
    document.querySelector("[data-delete-conversation]").dataset.action = url;
    document.querySelector("#rename-dialog form").dataset.api = url;
    document.getElementById("conversation-title").value = meta.title;
    document.getElementById("current-conversation").value = conversationId;
    document.getElementById("conversation-actions").hidden = false;
  }

  function refreshHistory() {
    const list = document.getElementById("conversations");
    if (!list || !window.htmx) return;
    const query = new URLSearchParams({
      current: conversationId ?? "",
      q: document.getElementById("conversation-search").value,
    });
    window.htmx.ajax("GET", `/partials/conversations?${query}`, {
      target: "#conversations",
      swap: "outerHTML",
    });
  }

  async function ask(question) {
    showNotice(notice, "", "error");
    controller = new AbortController();
    setBusy(true);
    let answer = null;
    let text = "";
    let finished = false;
    try {
      const response = await api("/api/chat/stream", {
        json: { conversation_id: conversationId, question },
        signal: controller.signal,
      });
      // Clear the composer only once the server has accepted the question.
      input.value = "";
      resizeInput();
      addMessage("user", question);
      answer = addMessage("assistant", "");
      setState(answer, "Thinking…");
      scrollToEnd(true);
      const content = answer.querySelector("[data-content]");
      for await (const { name, data } of readEvents(response)) {
        if (name === "meta") {
          adoptConversation(data);
        } else if (name === "delta") {
          setState(answer, "");
          text += data.text;
          renderAnswer(content, text);
        } else if (name === "done") {
          finished = true;
          text = data.content;
          renderAnswer(content, text);
          answer.querySelector("[data-copy]").hidden = false;
        } else if (name === "error") {
          finished = true;
          setState(answer, data.message, true);
        }
        scrollToEnd(false);
      }
      if (!finished) setState(answer, "The connection was interrupted.", true);
    } catch (error) {
      if (error.name === "AbortError") {
        if (answer) setState(answer, "Stopped.");
      } else if (answer) {
        setState(answer, "The connection was interrupted.", true);
      } else {
        showNotice(notice, error.message, "error");
      }
    }
    controller = null;
    setBusy(false);
    refreshHistory();
    input.focus();
  }

  function resizeInput() {
    input.rows = Math.min(8, Math.max(1, input.value.split("\n").length));
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const question = input.value.trim();
    if (question && !controller) ask(question);
  });
  input.addEventListener("input", resizeInput);
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      form.requestSubmit();
    }
  });
  stopButton.addEventListener("click", () => controller?.abort());

  root.addEventListener("click", async (event) => {
    const copy = event.target.closest("[data-copy]");
    if (copy) {
      const content = copy.closest("article").querySelector("[data-content]");
      const label = copy.querySelector("[data-copy-label]");
      try {
        await navigator.clipboard.writeText(content.textContent);
        label.textContent = "Copied";
      } catch {
        label.textContent = "Copy failed";
      }
      setTimeout(() => (label.textContent = "Copy answer"), 1500);
      return;
    }
    if (event.target.closest("[data-show-conversations]")) {
      // On a phone the list and the thread share the screen in turn.
      document.getElementById("conversation-panel").classList.remove("max-md:hidden");
      document.getElementById("thread").classList.add("max-md:hidden");
    }
  });

  // Answers rendered by the server arrive as plain text; keep citation labels hidden.
  for (const article of log.querySelectorAll('article[data-role="assistant"]')) {
    const content = article.querySelector("[data-content]");
    renderAnswer(content, content.textContent);
  }
  scrollToEnd(true);
})();
