/* Twiggy Genie SPA — Streaming Chat, Tool Trace, Live Cart, SSE Order Tracker, Voice & Group Orders */

const ALLERGEN_LIST = ["peanut", "tree_nut", "dairy", "gluten", "soy", "egg", "shellfish"];

const state = {
  token: localStorage.getItem("twiggy_token") || "",
  user: null,
  prefs: null,
  sessionId: localStorage.getItem("twiggy_session_id") || "",
  cart: null,
  orders: [],
  activePreview: null,
  orderStreams: {},
  isStreaming: false,
  groupCode: null,
};

const $ = (id) => document.getElementById(id);

function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function renderSimpleMarkdown(text) {
  let html = escapeHtml(text);
  html = html.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
  html = html.replace(/`([^`]+)`/g, "<code>$1</code>");
  html = html.replace(/\n/g, "<br/>");
  return html;
}

async function apiFetch(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (state.token) headers["Authorization"] = `Bearer ${state.token}`;
  if (options.body && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  const resp = await fetch(path, { ...options, headers });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    const msg = data?.detail?.message || data?.detail || data?.error || `Request failed (${resp.status})`;
    throw new Error(msg);
  }
  return data;
}

/* ---------------- Tabs ---------------- */
function switchTab(tabName) {
  document.querySelectorAll(".tab-panel").forEach((el) => el.classList.add("hidden"));
  const target = $(`tab-${tabName}`);
  if (target) target.classList.remove("hidden");

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    const active = btn.dataset.tab === tabName;
    btn.classList.toggle("bg-white", active);
    btn.classList.toggle("shadow-sm", active);
    btn.classList.toggle("text-slate-900", active);
    btn.classList.toggle("text-slate-600", !active);
  });

  if (tabName === "browse" && state.user) loadRestaurants();
  if (tabName === "orders" && state.user) loadOrders();
}

document.querySelectorAll(".tab-btn").forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});

/* ---------------- Auth & Profile ---------------- */
async function bootstrap() {
  // Check if URL is /group/<CODE>
  const match = window.location.pathname.match(/^\/group\/([A-Za-z0-9]+)/);
  if (match) {
    state.groupCode = match[1].toUpperCase();
  }

  if (state.token) {
    try {
      await loadMe();
    } catch {
      state.token = "";
      localStorage.removeItem("twiggy_token");
    }
  }

  if (!state.user && !state.groupCode) {
    $("authModal").classList.remove("hidden");
    renderWelcomeMessage();
  } else if (state.groupCode) {
    switchTab("group");
    loadGroupOrder(state.groupCode);
  }
}

async function loadMe() {
  const data = await apiFetch("/api/auth/me");
  state.user = data.user;
  state.prefs = data.preferences;
  updateUserUI();
  await Promise.all([loadCart(), loadOrders(), loadPreviousChatSession()]);
}

function updateUserUI() {
  const u = state.user;
  if (!u) return;
  $("authOpenBtn").classList.add("hidden");
  $("profileBtn").classList.remove("hidden");
  $("profileBtn").classList.add("inline-flex");
  $("profileChipText").textContent = `${u.name.split(" ")[0]} • ${u.city}`;
  $("headerSubtitle").textContent = `${u.city} • ${u.address}`;
  $("dietPill").textContent = `Diet: ${u.diet.toUpperCase()}`;
  $("allergenPill").textContent = `Allergens: ${u.allergens.length ? u.allergens.join(", ") : "None"}`;

  if (state.prefs) {
    $("mealContextPill").textContent = `${state.prefs.meal_slot}: ${state.prefs.contextual_suggestion}`;
  }
  renderQuickChips();
}

function renderQuickChips() {
  const chips = [
    "Order something spicy under ₹300 that arrives in 30 minutes",
    "Light meal under ₹350",
    "Dessert under ₹150",
    "What should I eat right now?",
    "Spicy veg paneer lao, jaldi aaye",
  ];
  if (state.prefs?.usual_order) {
    chips.unshift(`Order my usual from ${state.prefs.usual_order.restaurant_name}`);
  }
  $("quickChips").innerHTML = chips
    .map(
      (c) =>
        `<button type="button" class="quick-chip whitespace-nowrap text-xs px-3 py-1.5 rounded-full bg-white border border-slate-200 hover:border-orange-400 hover:text-orange-700 transition">${escapeHtml(c)}</button>`
    )
    .join("");
  document.querySelectorAll(".quick-chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("chatInput").value = btn.textContent;
      $("chatForm").dispatchEvent(new Event("submit"));
    });
  });
}

async function doLogin(email, password) {
  const data = await apiFetch("/api/auth/login", {
    method: "POST",
    body: JSON.stringify({ email, password }),
  });
  state.token = data.token;
  state.sessionId = "";
  localStorage.removeItem("twiggy_session_id");
  localStorage.setItem("twiggy_token", state.token);
  $("authModal").classList.add("hidden");
  await loadMe();
}

document.querySelectorAll(".demo-login-btn").forEach((btn) => {
  btn.addEventListener("click", async () => {
    try {
      await doLogin(btn.dataset.demoEmail, "Twiggy123!");
    } catch (err) {
      $("loginError").textContent = err.message;
      $("loginError").classList.remove("hidden");
    }
  });
});

$("loginForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("loginError").classList.add("hidden");
  try {
    await doLogin($("loginEmail").value, $("loginPassword").value);
  } catch (err) {
    $("loginError").textContent = err.message;
    $("loginError").classList.remove("hidden");
  }
});

$("signupForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("signupError").classList.add("hidden");
  try {
    const allergens = $("signupAllergens")
      .value.split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    const data = await apiFetch("/api/auth/signup", {
      method: "POST",
      body: JSON.stringify({
        name: $("signupName").value,
        email: $("signupEmail").value,
        password: $("signupPassword").value,
        city: $("signupCity").value,
        diet: $("signupDiet").value,
        address: $("signupAddress").value || null,
        allergens,
        default_budget: Number($("signupBudget").value || 500),
      }),
    });
    state.token = data.token;
    state.sessionId = "";
    localStorage.removeItem("twiggy_session_id");
    localStorage.setItem("twiggy_token", state.token);
    $("authModal").classList.add("hidden");
    await loadMe();
  } catch (err) {
    $("signupError").textContent = err.message;
    $("signupError").classList.remove("hidden");
  }
});

$("showLoginTab").addEventListener("click", () => {
  $("loginForm").classList.remove("hidden");
  $("signupForm").classList.add("hidden");
  $("showLoginTab").classList.add("border-orange-500", "text-orange-600");
  $("showSignupTab").classList.remove("border-orange-500", "text-orange-600");
});
$("showSignupTab").addEventListener("click", () => {
  $("signupForm").classList.remove("hidden");
  $("loginForm").classList.add("hidden");
  $("showSignupTab").classList.add("border-orange-500", "text-orange-600");
  $("showLoginTab").classList.remove("border-orange-500", "text-orange-600");
});
$("authOpenBtn").addEventListener("click", () => $("authModal").classList.remove("hidden"));
$("closeAuthModal").addEventListener("click", () => $("authModal").classList.add("hidden"));

/* Profile modal */
$("profileBtn").addEventListener("click", () => {
  if (!state.user) return;
  $("profCity").value = state.user.city;
  $("profAddress").value = state.user.address;
  $("profDiet").value = state.user.diet;
  $("profBudget").value = state.user.default_budget;
  $("profAllergensGrid").innerHTML = ALLERGEN_LIST.map((a) => {
    const checked = state.user.allergens.includes(a) ? "checked" : "";
    return `<label class="flex items-center gap-1.5 bg-slate-50 px-2.5 py-1.5 rounded-lg border border-slate-200 cursor-pointer">
      <input type="checkbox" value="${a}" class="prof-allergen accent-orange-500" ${checked}/>
      <span>${a}</span>
    </label>`;
  }).join("");
  $("profileModal").classList.remove("hidden");
});
$("closeProfileModal").addEventListener("click", () => $("profileModal").classList.add("hidden"));

$("profileForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const allergens = Array.from(document.querySelectorAll(".prof-allergen:checked")).map((c) => c.value);
  const data = await apiFetch("/api/auth/profile", {
    method: "PUT",
    body: JSON.stringify({
      city: $("profCity").value,
      address: $("profAddress").value,
      diet: $("profDiet").value,
      default_budget: Number($("profBudget").value || 500),
      allergens,
    }),
  });
  state.user = data.user;
  $("profileModal").classList.add("hidden");
  updateUserUI();
  loadCart();
});

$("logoutBtn").addEventListener("click", () => {
  localStorage.removeItem("twiggy_token");
  localStorage.removeItem("twiggy_session_id");
  window.location.reload();
});

/* MCP Token Modal */
$("mcpInfoBtn").addEventListener("click", () => {
  if (!state.token) {
    $("authModal").classList.remove("hidden");
    return;
  }
  $("mcpUrlText").textContent = `${window.location.origin}/mcp`;
  $("mcpTokenText").textContent = state.token;
  $("mcpModal").classList.remove("hidden");
});
$("closeMcpModal").addEventListener("click", () => $("mcpModal").classList.add("hidden"));
$("copyMcpTokenBtn").addEventListener("click", () => {
  navigator.clipboard.writeText(state.token);
  $("copyMcpTokenBtn").textContent = "Copied!";
  setTimeout(() => ($("copyMcpTokenBtn").textContent = "Copy Bearer Token"), 1500);
});

/* ---------------- Chat & Streaming Tool Trace ---------------- */
function renderWelcomeMessage() {
  const container = $("chatMessages");
  container.innerHTML = `
    <div class="max-w-xl bg-white border border-slate-200 rounded-2xl p-4 shadow-xs space-y-2">
      <div class="flex items-center gap-2">
        <span class="w-6 h-6 rounded-lg bg-orange-500 text-white text-xs font-bold flex items-center justify-center">G</span>
        <span class="font-semibold text-sm">Genie</span>
        <span class="text-[11px] px-2 py-0.5 rounded-full bg-orange-50 text-orange-700">Safe AI Ordering</span>
      </div>
      <p class="text-sm text-slate-700">
        Namaste! Tell me what you're craving (in English or Hinglish), your spice preference, budget, or ETA — I'll search Twiggy's 120 restaurants, enforce your diet &amp; allergen guardrails, and preview your cart before ordering.
      </p>
    </div>`;
}

async function loadPreviousChatSession() {
  try {
    const data = await apiFetch("/api/chat/sessions");
    const sessions = data.sessions || [];
    if (state.sessionId) {
      const found = sessions.find((s) => s.id === state.sessionId);
      if (found && found.messages.length) {
        renderWelcomeMessage();
        found.messages.forEach((m) => appendMessageBubble(m.role, m.content));
        return;
      }
    }
    renderWelcomeMessage();
  } catch {
    renderWelcomeMessage();
  }
}

$("newChatBtn").addEventListener("click", () => {
  state.sessionId = "";
  localStorage.removeItem("twiggy_session_id");
  renderWelcomeMessage();
});

function appendMessageBubble(role, text, toolCalls = []) {
  const wrap = document.createElement("div");
  wrap.className = role === "user" ? "flex justify-end" : "flex justify-start";

  if (role === "user") {
    wrap.innerHTML = `<div class="max-w-[82%] bg-orange-500 text-white rounded-2xl rounded-br-sm px-4 py-2.5 text-sm shadow-xs">${escapeHtml(text)}</div>`;
  } else {
    wrap.innerHTML = `
      <div class="max-w-[90%] sm:max-w-[82%] space-y-2">
        <div class="tool-trace-container space-y-1.5"></div>
        <div class="bg-white border border-slate-200 rounded-2xl rounded-bl-sm px-4 py-3 text-sm text-slate-800 shadow-xs msg-prose">${renderSimpleMarkdown(text)}</div>
        <div class="confirm-cta-slot"></div>
      </div>`;
  }
  $("chatMessages").appendChild(wrap);
  $("chatMessages").scrollTop = $("chatMessages").scrollHeight;
  return wrap;
}

function addToolTraceRow(traceContainer, toolName, args) {
  const details = document.createElement("details");
  details.className = "bg-slate-900 text-slate-100 rounded-xl px-3 py-2 text-xs";
  details.innerHTML = `
    <summary class="cursor-pointer flex items-center justify-between gap-2 select-none">
      <span class="flex items-center gap-2">
        <span class="w-2 h-2 rounded-full bg-amber-400 pulse-dot status-dot"></span>
        <span class="font-mono font-semibold text-orange-300">${escapeHtml(toolName)}</span>
        <span class="text-slate-400 truncate max-w-[240px]">${escapeHtml(JSON.stringify(args))}</span>
      </span>
      <span class="dur-badge text-[10px] text-slate-400">running...</span>
    </summary>
    <div class="mt-2 pt-2 border-t border-slate-700 space-y-1 font-mono text-[11px]">
      <div><span class="text-slate-400">Args:</span> ${escapeHtml(JSON.stringify(args))}</div>
      <pre class="res-pre text-emerald-300 whitespace-pre-wrap break-all max-h-40 overflow-y-auto custom-scroll">Waiting...</pre>
    </div>`;
  traceContainer.appendChild(details);
  $("chatMessages").scrollTop = $("chatMessages").scrollHeight;
  return details;
}

$("chatForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!state.user) {
    $("authModal").classList.remove("hidden");
    return;
  }
  const msg = $("chatInput").value.trim();
  if (!msg || state.isStreaming) return;
  $("chatInput").value = "";
  await sendChatMessage(msg);
});

async function sendChatMessage(msg) {
  state.isStreaming = true;
  $("sendBtn").disabled = true;
  appendMessageBubble("user", msg);

  const botWrap = appendMessageBubble("assistant", "");
  const traceContainer = botWrap.querySelector(".tool-trace-container");
  const proseEl = botWrap.querySelector(".msg-prose");
  const ctaSlot = botWrap.querySelector(".confirm-cta-slot");
  proseEl.innerHTML = `<span class="text-slate-400 text-xs">Genie is thinking...</span>`;

  let streamedText = "";
  let pendingPreview = false;
  const openTraceRows = [];

  try {
    const resp = await fetch("/api/chat/stream", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${state.token}`,
      },
      body: JSON.stringify({ message: msg, session_id: state.sessionId || null }),
    });
    if (!resp.ok) throw new Error(`Chat error (${resp.status})`);

    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split("\n\n");
      buffer = parts.pop() || "";

      for (const part of parts) {
        if (!part.startsWith("data: ")) continue;
        const ev = JSON.parse(part.slice(6));

        if (ev.type === "session") {
          state.sessionId = ev.session_id;
          localStorage.setItem("twiggy_session_id", state.sessionId);
        } else if (ev.type === "tool_call") {
          const row = addToolTraceRow(traceContainer, ev.name, ev.arguments);
          openTraceRows.push(row);
        } else if (ev.type === "tool_result") {
          const row = openTraceRows.shift();
          if (row) {
            const dot = row.querySelector(".status-dot");
            dot.classList.remove("pulse-dot", "bg-amber-400");
            const ok = ev.result?.ok !== false;
            dot.classList.add(ok ? "bg-emerald-400" : "bg-rose-400");
            row.querySelector(".dur-badge").textContent = `${ev.duration_ms}ms • ${ok ? "ok" : ev.result?.error_code || "blocked"}`;
            const pre = row.querySelector(".res-pre");
            pre.classList.toggle("text-rose-300", !ok);
            pre.textContent = JSON.stringify(ev.result, null, 2);
          }
          if (ev.name === "preview_order" && ev.result?.ok) {
            pendingPreview = true;
          }
          if (ev.name === "place_order" && ev.result?.ok) {
            pendingPreview = false;
            subscribeOrderStream(ev.result.order_id);
            loadOrders();
          }
        } else if (ev.type === "cart_update") {
          renderCart(ev.cart);
        } else if (ev.type === "token") {
          streamedText += ev.text;
          proseEl.innerHTML = renderSimpleMarkdown(streamedText);
          $("chatMessages").scrollTop = $("chatMessages").scrollHeight;
        } else if (ev.type === "done") {
          if (ev.reply) {
            proseEl.innerHTML = renderSimpleMarkdown(ev.reply);
          }
          if (ev.cart) renderCart(ev.cart);
          if (pendingPreview && !ev.cart?.empty) {
            ctaSlot.innerHTML = `
              <button type="button" class="quick-confirm-btn text-xs font-semibold px-3 py-1.5 rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white shadow-xs">
                ✓ Yes, Place Order Now
              </button>`;
            ctaSlot.querySelector(".quick-confirm-btn").addEventListener("click", () => {
              sendChatMessage("Yes, confirm and place the order");
            });
          }
          if ($("ttsToggle").checked && ev.reply && "speechSynthesis" in window) {
            window.speechSynthesis.cancel();
            window.speechSynthesis.speak(new SpeechSynthesisUtterance(ev.reply.replace(/[*`#]/g, "")));
          }
        }
      }
    }
  } catch (err) {
    proseEl.innerHTML = `<span class="text-rose-600">Error: ${escapeHtml(err.message)}</span>`;
  } finally {
    state.isStreaming = false;
    $("sendBtn").disabled = false;
  }
}

/* ---------------- Voice Ordering (Bonus) ---------------- */
$("voiceBtn").addEventListener("click", () => {
  const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SpeechRec) {
    alert("Speech recognition is not supported in this browser (try Chrome or Edge).");
    return;
  }
  const rec = new SpeechRec();
  rec.lang = "en-IN";
  rec.interimResults = false;
  $("voiceBtn").classList.add("voice-active", "text-orange-600", "border-orange-400");
  rec.onresult = (event) => {
    const transcript = event.results[0][0].transcript;
    $("chatInput").value = transcript;
    $("chatForm").dispatchEvent(new Event("submit"));
  };
  rec.onend = () => {
    $("voiceBtn").classList.remove("voice-active", "text-orange-600", "border-orange-400");
  };
  rec.start();
});

/* ---------------- Live Cart Sidebar ---------------- */
async function loadCart() {
  if (!state.token) return;
  const cart = await apiFetch("/api/cart");
  renderCart(cart);
}

function renderCart(cart) {
  state.cart = cart;
  if (!cart || cart.empty) {
    $("cartRestSubtitle").textContent = "Cart is empty";
    $("clearCartBtn").classList.add("hidden");
    $("cartFooter").classList.add("hidden");
    $("cartItemsContainer").innerHTML = `<div class="text-center py-10 text-slate-400 text-xs">Ask Genie to add dishes, or browse restaurants to build your cart.</div>`;
    return;
  }

  $("cartRestSubtitle").textContent = `${cart.restaurant.name} (${cart.restaurant.city})`;
  $("clearCartBtn").classList.remove("hidden");
  $("cartFooter").classList.remove("hidden");

  $("cartItemsContainer").innerHTML = cart.items
    .map(
      (it) => `
      <div class="p-3 rounded-xl border border-slate-200 bg-slate-50 flex items-center justify-between gap-2">
        <div class="min-w-0">
          <div class="text-xs font-semibold truncate">${escapeHtml(it.name)}</div>
          <div class="text-[11px] text-slate-500">₹${it.unit_price} • Spice ${it.spice_level}/5 • ${it.veg_type}</div>
        </div>
        <div class="flex items-center gap-1.5 shrink-0">
          <button data-dish="${it.dish_id}" data-qty="${it.quantity - 1}" class="cart-qty-btn w-6 h-6 rounded-lg bg-white border border-slate-200 text-xs font-bold hover:bg-slate-100">-</button>
          <span class="text-xs font-semibold w-5 text-center">${it.quantity}</span>
          <button data-dish="${it.dish_id}" data-qty="${it.quantity + 1}" class="cart-qty-btn w-6 h-6 rounded-lg bg-white border border-slate-200 text-xs font-bold hover:bg-slate-100">+</button>
        </div>
      </div>`
    )
    .join("");

  document.querySelectorAll(".cart-qty-btn").forEach((b) => {
    b.addEventListener("click", async () => {
      await apiFetch("/api/cart/items", {
        method: "POST",
        body: JSON.stringify({ dish_id: b.dataset.dish, quantity: Number(b.dataset.qty), mode: "set" }),
      });
      await loadCart();
    });
  });

  $("cartSubtotal").textContent = `₹${cart.subtotal}`;
  $("cartTotal").textContent = `₹${cart.total}`;
  $("cartEtaRow").textContent = `Estimated Delivery: ~${cart.estimated_eta_minutes} mins to ${cart.delivery_address}`;

  const warnings = [];
  if (cart.requires_high_value_reconfirm) warnings.push("High-value order (>₹2,000): double confirmation required.");
  if (cart.exceeds_budget) warnings.push(`Exceeds your ₹${cart.user_budget} budget.`);
  if (warnings.length) {
    $("cartWarningBox").textContent = warnings.join(" ");
    $("cartWarningBox").classList.remove("hidden");
  } else {
    $("cartWarningBox").classList.add("hidden");
  }
}

$("clearCartBtn").addEventListener("click", async () => {
  const cart = await apiFetch("/api/cart", { method: "DELETE" });
  renderCart(cart);
});

$("previewOrderBtn").addEventListener("click", async () => {
  try {
    const prev = await apiFetch("/api/orders/preview", { method: "POST", body: JSON.stringify({}) });
    state.activePreview = prev;
    $("confirmModalBody").innerHTML = `
      <div class="p-3 rounded-xl bg-slate-50 border border-slate-200 space-y-1.5">
        <div class="font-semibold text-sm">${escapeHtml(prev.restaurant.name)}</div>
        ${prev.items.map((i) => `<div class="flex justify-between"><span>${i.quantity}× ${escapeHtml(i.name)}</span><span>₹${i.line_total}</span></div>`).join("")}
        <div class="border-t border-slate-200 pt-1.5 flex justify-between font-bold text-sm"><span>Total</span><span>₹${prev.total}</span></div>
        <div class="text-slate-500">ETA: ~${prev.estimated_eta_minutes} mins • Address: ${escapeHtml(prev.delivery_address)}</div>
        <div class="text-[11px] font-mono text-slate-400">Confirmation ID: ${prev.confirmation_id}</div>
      </div>`;
    $("highValueCheckbox").checked = false;
    $("highValueCheckWrap").classList.toggle("hidden", !prev.requires_high_value_reconfirm);
    $("confirmModal").classList.remove("hidden");
  } catch (err) {
    alert(err.message);
  }
});

$("closeConfirmModal").addEventListener("click", () => $("confirmModal").classList.add("hidden"));
$("cancelConfirmModal").addEventListener("click", () => $("confirmModal").classList.add("hidden"));

$("confirmPlaceOrderBtn").addEventListener("click", async () => {
  if (!state.activePreview) return;
  if (state.activePreview.requires_high_value_reconfirm && !$("highValueCheckbox").checked) {
    alert("Please check the high-value (>₹2,000) re-confirmation box first.");
    return;
  }
  try {
    const ord = await apiFetch("/api/orders", {
      method: "POST",
      body: JSON.stringify({
        confirmation_id: state.activePreview.confirmation_id,
        high_value_confirmed: state.activePreview.requires_high_value_reconfirm,
      }),
    });
    $("confirmModal").classList.add("hidden");
    await Promise.all([loadCart(), loadOrders()]);
    subscribeOrderStream(ord.order_id);
    switchTab("orders");
  } catch (err) {
    alert(err.message);
  }
});

/* ---------------- Browse Restaurants & Menus ---------------- */
$("browseSearchBtn").addEventListener("click", loadRestaurants);

async function loadRestaurants() {
  const params = new URLSearchParams();
  if ($("browseQuery").value.trim()) params.set("query", $("browseQuery").value.trim());
  if ($("browseCity").value) params.set("city", $("browseCity").value);
  if ($("browseMaxPrice").value) params.set("max_price", $("browseMaxPrice").value);
  if ($("browseMaxEta").value) params.set("max_eta_minutes", $("browseMaxEta").value);
  if ($("browseIncludeClosed").checked) params.set("include_closed", "true");
  params.set("limit", "24");

  const data = await apiFetch(`/api/restaurants?${params.toString()}`);
  const list = data.restaurants || [];
  if (!list.length) {
    $("browseResults").innerHTML = `<div class="col-span-full text-center text-sm text-slate-500 py-10">No safe restaurants matched your filters.</div>`;
    return;
  }
  $("browseResults").innerHTML = list
    .map(
      (r) => `
      <div class="bg-white border border-slate-200 rounded-2xl p-4 flex flex-col justify-between gap-3 shadow-xs ${!r.is_open ? "opacity-65" : ""}">
        <div>
          <div class="flex items-start justify-between gap-2">
            <div>
              <h3 class="font-bold text-sm">${escapeHtml(r.name)} <span class="text-xs font-mono text-slate-400">(${r.id})</span></h3>
              <p class="text-xs text-slate-500">${escapeHtml(r.cuisine)} • ${escapeHtml(r.city)} • ${r.distance_km} km</p>
            </div>
            <span class="text-xs font-semibold px-2 py-0.5 rounded-lg ${r.is_open ? "bg-emerald-50 text-emerald-700" : "bg-rose-50 text-rose-700"}">
              ${r.is_open ? `★ ${r.rating} • ~${r.estimated_eta_minutes}m` : "CLOSED"}
            </span>
          </div>
          <p class="text-xs text-slate-600 mt-2">${escapeHtml(r.description_note)}</p>
        </div>
        <div class="flex items-center justify-between pt-2 border-t border-slate-100">
          <span class="text-[11px] text-slate-500">${r.matching_safe_dish_count} safe dishes</span>
          <button data-rest="${r.id}" class="view-menu-btn text-xs font-semibold px-3 py-1.5 rounded-xl bg-orange-50 text-orange-700 hover:bg-orange-100">
            View Menu
          </button>
        </div>
      </div>`
    )
    .join("");

  document.querySelectorAll(".view-menu-btn").forEach((b) => {
    b.addEventListener("click", () => openMenuModal(b.dataset.rest));
  });
}

async function openMenuModal(restId) {
  const data = await apiFetch(`/api/restaurants/${restId}/menu`);
  const r = data.restaurant;
  $("menuModalTitle").textContent = `${r.name} (${r.id})`;
  $("menuModalMeta").textContent = `${r.cuisine} • ${r.city} • ${r.is_open ? `Open (${r.open_hours})` : "CLOSED"} • Travel ~${r.travel_minutes}m`;

  $("menuModalBody").innerHTML = data.dishes
    .map(
      (d) => `
      <div class="p-3 rounded-xl border ${d.orderable ? "border-slate-200 bg-white" : "border-rose-100 bg-rose-50/40"} flex items-center justify-between gap-3">
        <div>
          <div class="flex items-center gap-2">
            <span class="text-xs font-semibold">${escapeHtml(d.name)}</span>
            <span class="text-[10px] px-1.5 py-0.5 rounded bg-slate-100 text-slate-600">${d.veg_type}${d.jain_friendly ? " • Jain" : ""}</span>
          </div>
          <div class="text-[11px] text-slate-500">₹${d.price} • ETA ~${d.estimated_eta_minutes}m • Spice ${d.spice_level}/5 ${d.allergens.length ? `• Allergens: ${d.allergens.join(", ")}` : ""}</div>
          ${d.safety_blocked_reason ? `<div class="text-[11px] text-rose-600 mt-0.5">Blocked: ${escapeHtml(d.safety_blocked_reason)}</div>` : ""}
        </div>
        <button data-dish="${d.id}" ${!d.orderable ? "disabled" : ""} class="menu-add-btn px-3 py-1.5 rounded-xl text-xs font-semibold ${d.orderable ? "bg-orange-500 hover:bg-orange-600 text-white" : "bg-slate-200 text-slate-400 cursor-not-allowed"}">
          ${d.orderable ? "Add" : "Blocked"}
        </button>
      </div>`
    )
    .join("");

  document.querySelectorAll(".menu-add-btn:not([disabled])").forEach((b) => {
    b.addEventListener("click", async () => {
      try {
        const cart = await apiFetch("/api/cart/items", {
          method: "POST",
          body: JSON.stringify({ dish_id: b.dataset.dish, quantity: 1 }),
        });
        renderCart(cart);
        b.textContent = "Added ✓";
        setTimeout(() => (b.textContent = "Add"), 900);
      } catch (err) {
        if (err.message.includes("replace_cart=true") && confirm(`${err.message}\n\nReplace current cart with this restaurant?`)) {
          const cart = await apiFetch("/api/cart/items", {
            method: "POST",
            body: JSON.stringify({ dish_id: b.dataset.dish, quantity: 1, replace_cart: true }),
          });
          renderCart(cart);
        } else {
          alert(err.message);
        }
      }
    });
  });

  $("menuModal").classList.remove("hidden");
}
$("closeMenuModal").addEventListener("click", () => $("menuModal").classList.add("hidden"));

/* ---------------- Orders & Live SSE Tracker ---------------- */
$("refreshOrdersBtn").addEventListener("click", loadOrders);

async function loadOrders() {
  if (!state.token) return;
  const data = await apiFetch("/api/orders");
  state.orders = data.orders || [];
  renderOrders();
  const active = state.orders.filter((o) => !["DELIVERED", "CANCELLED"].includes(o.status));
  $("activeOrdersBadge").textContent = String(active.length);
  $("activeOrdersBadge").classList.toggle("hidden", active.length === 0);
  active.forEach((o) => subscribeOrderStream(o.order_id));
  renderMiniOrderCard(active[0] || null);
}

function subscribeOrderStream(orderId) {
  if (state.orderStreams[orderId] || !state.token) return;
  const es = new EventSource(`/api/orders/${orderId}/stream?token=${encodeURIComponent(state.token)}`);
  state.orderStreams[orderId] = es;
  es.onmessage = (e) => {
    const payload = JSON.parse(e.data);
    if (payload.type === "order_update") {
      const updated = payload.order;
      const idx = state.orders.findIndex((o) => o.order_id === updated.order_id);
      if (idx >= 0) state.orders[idx] = updated;
      else state.orders.unshift(updated);
      renderOrders();
      const active = state.orders.filter((o) => !["DELIVERED", "CANCELLED"].includes(o.status));
      renderMiniOrderCard(active[0] || updated);
      if (["DELIVERED", "CANCELLED"].includes(updated.status)) {
        es.close();
        delete state.orderStreams[orderId];
      }
    }
  };
  es.onerror = () => {
    es.close();
    delete state.orderStreams[orderId];
  };
}

function renderMiniOrderCard(order) {
  const el = $("liveOrderMiniCard");
  if (!order) {
    el.classList.add("hidden");
    return;
  }
  el.classList.remove("hidden");
  el.innerHTML = `
    <div class="flex items-center justify-between text-xs">
      <span class="font-bold text-emerald-800">${escapeHtml(order.order_id)}</span>
      <span class="px-2 py-0.5 rounded-full bg-emerald-600 text-white text-[10px] font-semibold">${order.status}</span>
    </div>
    <div class="text-[11px] text-emerald-900">${escapeHtml(order.restaurant_name)} • ₹${order.total} • ETA ~${order.eta_remaining_minutes}m</div>`;
}

function renderOrders() {
  if (!state.orders.length) {
    $("ordersList").innerHTML = `<div class="text-sm text-slate-500 text-center py-10">No orders yet.</div>`;
    return;
  }
  $("ordersList").innerHTML = state.orders
    .map((o) => {
      const stages = o.timeline
        .map(
          (st) => `<div class="flex-1 text-center">
            <div class="h-1.5 rounded-full ${st.completed ? "bg-emerald-500" : "bg-slate-200"}"></div>
            <div class="text-[10px] mt-1 ${st.current ? "font-bold text-emerald-700" : "text-slate-400"}">${st.stage.replaceAll("_", " ")}</div>
          </div>`
        )
        .join("");
      const active = !["DELIVERED", "CANCELLED"].includes(o.status);
      return `
        <div class="bg-white border border-slate-200 rounded-2xl p-4 space-y-3 shadow-xs">
          <div class="flex items-center justify-between">
            <div>
              <div class="font-bold text-sm">${escapeHtml(o.restaurant_name)} <span class="text-xs font-mono text-slate-400">${o.order_id}</span></div>
              <div class="text-xs text-slate-500">₹${o.total} • ${escapeHtml(o.delivery_address)}</div>
            </div>
            <span class="text-xs font-semibold px-2.5 py-1 rounded-full ${o.status === "CANCELLED" ? "bg-rose-100 text-rose-700" : "bg-emerald-100 text-emerald-800"}">${o.status}</span>
          </div>
          <div class="flex gap-1.5">${stages}</div>
          <div class="text-xs text-slate-600">${o.items.map((i) => `${i.quantity}× ${escapeHtml(i.name)}`).join(", ")}</div>
          ${
            active
              ? `<div class="flex gap-2 pt-1">
                  <button data-oid="${o.order_id}" class="advance-order-btn text-xs px-3 py-1.5 rounded-lg bg-slate-900 text-white">Simulate Next Stage</button>
                  <button data-oid="${o.order_id}" class="cancel-order-btn text-xs px-3 py-1.5 rounded-lg border border-rose-200 text-rose-600 hover:bg-rose-50">Cancel Order</button>
                 </div>`
              : ""
          }
        </div>`;
    })
    .join("");

  document.querySelectorAll(".advance-order-btn").forEach((b) => {
    b.addEventListener("click", async () => {
      await apiFetch(`/api/orders/${b.dataset.oid}/advance`, { method: "POST" });
      await loadOrders();
    });
  });
  document.querySelectorAll(".cancel-order-btn").forEach((b) => {
    b.addEventListener("click", async () => {
      try {
        await apiFetch(`/api/orders/${b.dataset.oid}/cancel`, { method: "POST", body: JSON.stringify({}) });
        await loadOrders();
      } catch (err) {
        alert(err.message);
      }
    });
  });
}

/* ---------------- Group Orders (Bonus) ---------------- */
$("groupCreateBtn").addEventListener("click", async () => {
  if (!state.user) return $("authModal").classList.remove("hidden");
  try {
    const g = await apiFetch("/api/group-orders", {
      method: "POST",
      body: JSON.stringify({
        restaurant_id: $("groupCreateRestId").value.trim(),
        title: $("groupCreateTitle").value.trim() || null,
      }),
    });
    renderGroupOrder(g);
  } catch (err) {
    alert(err.message);
  }
});

$("groupJoinBtn").addEventListener("click", () => {
  const code = $("groupJoinCode").value.trim();
  if (code) loadGroupOrder(code);
});

async function loadGroupOrder(code) {
  try {
    const g = await apiFetch(`/api/group-orders/${code}`);
    renderGroupOrder(g);
  } catch (err) {
    alert(err.message);
  }
}

function renderGroupOrder(g) {
  const el = $("groupOrderContainer");
  el.classList.remove("hidden");
  const shareUrl = `${window.location.origin}/group/${g.code}`;
  el.innerHTML = `
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div>
        <div class="font-bold text-sm">${escapeHtml(g.title)} (${g.code})</div>
        <div class="text-xs text-slate-500">${escapeHtml(g.restaurant_name)} (${g.restaurant_id}) • Status: ${g.status}</div>
      </div>
      <div class="text-xs bg-slate-100 px-2.5 py-1 rounded-lg font-mono">${escapeHtml(shareUrl)}</div>
    </div>
    <div class="space-y-1 text-xs">
      ${g.items.length ? g.items.map((i) => `<div class="flex justify-between p-2 bg-slate-50 rounded-lg"><span><b>${escapeHtml(i.guest_name)}:</b> ${i.quantity}× ${escapeHtml(i.name)}</span><span>₹${i.unit_price * i.quantity}</span></div>`).join("") : '<div class="text-slate-400">No items added yet.</div>'}
    </div>
    <div class="flex gap-2">
      <input id="grpGuestName" type="text" placeholder="Your name" class="flex-1 border border-slate-200 rounded-lg px-2.5 py-1.5 text-xs" />
      <input id="grpDishId" type="text" placeholder="Dish ID (e.g. D0005)" class="w-36 border border-slate-200 rounded-lg px-2.5 py-1.5 text-xs uppercase" />
      <button id="grpAddBtn" class="px-3 py-1.5 rounded-lg bg-orange-500 text-white text-xs font-semibold">Add Dish</button>
    </div>
    ${state.user ? `<button id="grpImportBtn" class="w-full py-2 rounded-xl bg-emerald-600 text-white text-xs font-semibold">Import Group Items Into My Cart (₹${g.total})</button>` : ""}`;

  $("grpAddBtn").addEventListener("click", async () => {
    try {
      const updated = await apiFetch(`/api/group-orders/${g.code}/items`, {
        method: "POST",
        body: JSON.stringify({
          guest_name: $("grpGuestName").value || "Friend",
          dish_id: $("grpDishId").value.trim(),
          quantity: 1,
        }),
      });
      renderGroupOrder(updated);
    } catch (err) {
      alert(err.message);
    }
  });

  if ($("grpImportBtn")) {
    $("grpImportBtn").addEventListener("click", async () => {
      try {
        const cart = await apiFetch(`/api/group-orders/${g.code}/import`, { method: "POST" });
        renderCart(cart);
        switchTab("chat");
      } catch (err) {
        alert(err.message);
      }
    });
  }
}

bootstrap();
