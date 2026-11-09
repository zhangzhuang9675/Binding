import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Icon } from "./ui";

const EVENT = "binding-feedback";
const DURATION = 5000;

export function notify(message, kind = "success") {
  const detail = typeof message === "string" ? { text: message, error: kind === "error" } : message;
  if (detail?.text) window.dispatchEvent(new CustomEvent(EVENT, { detail }));
}

export function useErrorFeedback(error) {
  useEffect(() => { if (error) notify(String(error), "error"); }, [error]);
}

export function useFeedbackError(initial = "") {
  const [state, setState] = useState({ error: initial });
  const setError = useCallback(value => setState(previous => ({ error: typeof value === "function" ? value(previous.error) : value })), []);
  useEffect(() => { if (state.error) notify(String(state.error), "error"); }, [state]);
  return [state.error, setError];
}

export function FeedbackViewport() {
  const [messages, setMessages] = useState([]);
  const [container, setContainer] = useState(document.body);
  const sequence = useRef(0);
  const viewport = useRef(null);

  useLayoutEffect(() => {
    const receive = ({ detail }) => {
      const text = String(detail.text || "").trim();
      if (!text) return;
      const item = { id: ++sequence.current, text, error: Boolean(detail.error), expires: Date.now() + DURATION };
      setMessages(previous => [...previous.filter(row => row.text !== item.text || row.error !== item.error), item].slice(-3));
    };
    window.addEventListener(EVENT, receive);
    return () => window.removeEventListener(EVENT, receive);
  }, []);

  useEffect(() => {
    if (!messages.length) return;
    const next = Math.min(...messages.map(row => row.expires));
    const timer = window.setTimeout(() => setMessages(previous => previous.filter(row => row.expires > Date.now())), Math.max(0, next - Date.now()));
    return () => window.clearTimeout(timer);
  }, [messages]);

  useLayoutEffect(() => {
    const update = () => setContainer([...document.querySelectorAll("dialog[open]")].at(-1) || document.body);
    update();
    const observer = new MutationObserver(update);
    observer.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ["open"] });
    return () => observer.disconnect();
  }, []);

  useLayoutEffect(() => {
    const element = viewport.current;
    // An operation can close its dialog in the same commit that emits feedback.
    // The observer moves the viewport to body after the old dialog detaches.
    if (messages.length && element?.isConnected && element.showPopover && !element.matches(":popover-open")) element.showPopover();
  }, [messages, container]);

  if (!messages.length) return null;
  const popover = typeof HTMLElement.prototype.showPopover === "function" ? "manual" : undefined;
  return createPortal(<div ref={viewport} className="toast-viewport" popover={popover} aria-label="操作提示">
    {messages.map(item => <div key={item.id} className={`toast-message ${item.error ? "error" : "success"}`} role={item.error ? "alert" : "status"} aria-atomic="true">
      <Icon name={item.error ? "info" : "check"} size={21} />
      <div className="toast-copy"><strong>{item.error ? "操作失败" : "操作成功"}</strong><p>{item.text}</p></div>
      <button type="button" className="toast-close" aria-label="关闭提示" title="关闭提示" onClick={() => setMessages(previous => previous.filter(row => row.id !== item.id))}>×</button>
    </div>)}
  </div>, container);
}
