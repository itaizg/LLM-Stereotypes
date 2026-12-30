"use strict";
const TOKEN = "__TOKEN__";
const $ = (id) => document.getElementById(id);
const words = (state) => state.replaceAll("_", " ");
const plural = (count, word) => `${count.toLocaleString()} ${word}${count === 1 ? "" : "s"}`;

function el(tag, content, className) {
  const node = document.createElement(tag);
  if (content !== undefined) node.textContent = content;
  if (className) node.className = className;
  return node;
}

// Written only when it changed, so focus, selection and screen readers are left alone.
function setText(node, content) { if (node.textContent !== content) node.textContent = content; }
function setClass(node, name) { if (node.className !== name) node.className = name; }

async function answered(answer) {
  const body = await answer.json();
  if (!answer.ok) throw Object.assign(new Error(body.error), { refused: answer.status < 500, plan: body.plan });
  return body;
}

async function get(path) { return answered(await fetch(path)); }

async function post(path, body) {
  return answered(await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Console-Token": TOKEN },
    body: JSON.stringify(body || {}),
  }));
}

// Kept apart from the status line, which the next poll writes again.
function showProblem(message) {
  $("problem").textContent = message;
  $("problem").hidden = !message;
}
