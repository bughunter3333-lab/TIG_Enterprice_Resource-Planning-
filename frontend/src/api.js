import { localDay } from './lib/localDay';
import { addStep, SERVER_ERROR } from './lib/crashContext';

const BASE = '/api';

// A gateway, a proxy or a host that has stopped serving answers with HTML, not
// JSON, so `detail` comes back empty and the status number is the only thing
// left to show. Name the condition instead — an operator can act on "the server
// is down" and cannot act on "503".
const UNREACHABLE_STATUSES = [502, 503, 504];

function errorMessage(detail, status, fallback) {
  if (Array.isArray(detail)) return detail.map(d => d.msg || JSON.stringify(d)).join('; ');
  if (typeof detail === 'string') return detail;
  // A structured detail carries a written message — flattening it to the
  // status code throws away the only part a person can act on.
  if (detail && detail.message) return detail.message;
  if (UNREACHABLE_STATUSES.includes(status)) {
    return "Can't reach the server — it may be down or restarting.";
  }
  return fallback;
}

// A step for the crash report: the path without its query, which can carry
// what someone searched for.
const pathOnly = (path) => String(path).split('?')[0];

async function request(path, options = {}) {
  const method = (options.method || 'GET').toUpperCase();
  // Sending a crash report is not a step of the crash it reports.
  const quiet = path.startsWith('/crash-reports');
  const started = Date.now();
  let res;
  try {
    res = await fetch(`${BASE}${path}`, {
      credentials: 'include',
      headers: { 'Content-Type': 'application/json', ...options.headers },
      ...options,
      body: options.body ? JSON.stringify(options.body) : undefined,
    });
  } catch (e) {
    if (!quiet) addStep('api', `${method} ${pathOnly(path)} → no answer`);
    throw e;
  }
  if (!quiet) addStep('api', `${method} ${pathOnly(path)} → ${res.status} (${Date.now() - started} ms)`);

  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    const detail = err.detail;
    // Reading the body first matters: a rejected sign-in is a 401 like any
    // other, and returning early on the status threw away the server's reason
    // ("Invalid username or password") in favour of the HTTP condition.
    if (res.status === 401) window.dispatchEvent(new Event('auth:logout'));
    const error = new Error(errorMessage(detail, res.status, `Request failed: ${res.status}`));
    error.status = res.status;
    error.detail = detail;
    // The server's id for this request: its log lines carry it too.
    error.requestId = res.headers?.get?.('X-Request-ID') ?? null;
    if (res.status >= 500 && !quiet) {
      window.dispatchEvent(new CustomEvent(SERVER_ERROR, {
        detail: { message: error.message, requestId: error.requestId, method, path: pathOnly(path) },
      }));
    }
    throw error;
  }
  // `raw`: the response itself, for a body that is not JSON (a CSV file).
  if (options.raw) return res;
  return res.status === 204 ? null : res.json();
}

// ── Field normalizers ────────────────────────────────────────────────────────

function normalizeJob(j) {
  if (!j) return j;
  const totalEx = parseFloat(j.total_ex ?? j.subtotal ?? 0);
  const totalInc = parseFloat(j.total_inc ?? j.total ?? 0);
  const tax = parseFloat(j.tax ?? (totalInc - totalEx));
  const rawItems = j.items ?? [];
  // The version this copy was loaded at, sent back on save so a concurrent
  // edit conflicts instead of being silently overwritten. A counter, not a
  // timestamp: `updated_at` moves about once every 10ms, so two saves in one
  // tick shared a token and the stale one was accepted as current.
  const version = j.version ?? j.jobVersion ?? null;
  const updatedAt = j.updated_at ?? j.updatedAt ?? null;
  const cost = rawItems
    .filter(i => (i.display_type ?? i.displayType ?? 'product') === 'product')
    .reduce((s, i) => s + parseFloat(i.purchase_price ?? i.purchasePrice ?? 0) * (i.qty ?? 0), 0);
  const marginTotal = totalEx - cost;
  const marginPct = totalEx > 0 ? Math.round((marginTotal / totalEx) * 100) : 0;
  return {
    id: j.id,
    version,
    updatedAt,
    customer: j.customer_name ?? j.customer,
    customerId: j.customer_id ?? j.customerId,
    status: j.status,
    invoice: j.invoice,
    dateIn: j.date_in ?? j.dateIn,
    due: j.due,
    out: j.out,
    quote: j.quote,
    priority: j.priority,
    orderCategory: j.order_category ?? j.orderCategory ?? 'Normal',
    type: j.type,
    assignedTo: j.assigned_to ?? j.assignedTo,
    subtotal: totalEx,
    tax: tax,
    total: totalInc,
    invoicePaid: parseFloat(j.deposit ?? j.invoicePaid ?? 0),
    balanceDue: parseFloat(j.balance_due ?? j.balanceDue ?? 0),
    // Credit notes applied to the invoice: total less paid less this is owed.
    credited: parseFloat(j.credited ?? 0),
    // The day it was invoiced (server-owned): a credit note is never dated before it.
    invoiceDate: j.invoice_date ?? j.invoiceDate ?? '',
    paymentMethod: j.payment_method ?? j.paymentMethod ?? 'Account',
    shippingAddress: j.shipping_address ?? j.shippingAddress ?? '',
    notes: j.notes,
    // Jim2 fields
    custRef: j.cust_ref ?? j.custRef ?? '',
    ourRef: j.our_ref ?? j.ourRef ?? '',
    description: j.description ?? '',
    shipTo: j.ship_to ?? j.shipTo ?? '',
    projectNo: j.project_no ?? j.projectNo ?? '',
    itemNo: j.item_no ?? j.itemNo ?? '',
    serialNo: j.serial_no ?? j.serialNo ?? '',
    nameContact: j.name_contact ?? j.nameContact ?? '',
    // Jim2 Sprint-2 fields
    priceLevel: j.price_level ?? j.priceLevel ?? '',
    accMgr: j.acc_mgr ?? j.accMgr ?? '',
    invoiceDesc: j.invoice_desc ?? j.invoiceDesc ?? '',
    exJobRef: j.ex_job_ref ?? j.exJobRef ?? '',
    requestedBy: j.requested_by ?? j.requestedBy ?? '',
    lockRate: j.lock_rate ?? j.lockRate ?? false,
    // ERP enhancement fields
    paymentStatus: j.payment_status ?? j.paymentStatus ?? 'unpaid',
    commitmentDate: j.commitment_date ?? j.commitmentDate ?? '',
    validityDate: j.validity_date ?? j.validityDate ?? '',
    locked: j.locked ?? false,
    statusChangedAt: j.status_changed_at ?? j.statusChangedAt ?? null,
    customerWatchout: j.customer_watchout ?? j.customerWatchout ?? '',
    invoiceStatus: j.invoice_status ?? j.invoiceStatus ?? 'not_invoiced',
    proofStatus: j.proof_status ?? j.proofStatus ?? 'none',
    proofNotes: j.proof_notes ?? j.proofNotes ?? '',
    // Production / dispatch fields
    dispatchedAt: j.dispatched_at ?? j.dispatchedAt ?? '',
    // Written on the job when it is despatched (it used to live in a comment).
    shipVia: j.ship_via ?? '',
    connote: j.connote ?? '',
    branch: j.branch ?? 'HQ',
    shipToId: j.ship_to_id ?? j.shipToId ?? null,
    weightTotal: parseFloat(j.weight_total ?? j.weightTotal ?? 0),
    fuelLevy: parseFloat(j.fuel_levy ?? j.fuelLevy ?? 0),
    totalInc: parseFloat(j.total_inc ?? j.total ?? 0),
    // Derived margin (sell revenue ex GST minus product cost)
    cost,
    marginTotal,
    marginPct,
    items: rawItems.map(normalizeJobItem),
    comments: (j.comments ?? []).map(normalizeComment),
  };
}

function normalizeJobItem(i) {
  return {
    id: i.id,
    sort: i.sort ?? 0,
    displayType: i.display_type ?? i.displayType ?? 'product',
    description: i.description,
    sizes: i.sizes,
    stockCode: i.stock_code ?? i.stockCode,
    decorationType: i.decoration_type ?? i.decorationType ?? 'None',
    embCode: i.emb_code ?? i.embCode ?? '',
    trsCode: i.trs_code ?? i.trsCode ?? '',
    decCode: i.dec_code ?? i.decCode ?? '',
    stitchCount: i.stitch_count ?? i.stitchCount ?? '',
    colorCount: i.color_count ?? i.colorCount ?? '',
    decPosition: i.dec_position ?? i.decPosition ?? '',
    order: i.order_qty ?? i.order ?? 0,
    supply: i.supply_qty ?? i.supply ?? 0,
    qty: i.qty ?? 0,
    bOrd: i.b_ord ?? i.bOrd ?? 0,
    qtyPick: i.qty_pick ?? i.qtyPick ?? 0,
    qtyDelivered: i.qty_delivered ?? i.qtyDelivered ?? 0,
    qtyInvoiced: i.qty_invoiced ?? i.qtyInvoiced ?? 0,
    purchasePrice: parseFloat(i.purchase_price ?? i.purchasePrice ?? 0),
    margin: parseFloat(i.margin ?? 0),
    marginPercent: parseFloat(i.margin_percent ?? i.marginPercent ?? 0),
    discount: parseFloat(i.discount ?? 0),
    priceEx: parseFloat(i.price_ex ?? i.priceEx ?? 0),
    priceInc: parseFloat(i.price_inc ?? i.priceInc ?? 0),
    // Priced inc GST (the online store's shelf price): totals its inc price.
    pricedInc: !!(i.priced_inc ?? i.pricedInc),
    total: parseFloat(i.total ?? 0),
    hide: i.hide ?? false,
    taxType: i.tax_type ?? i.taxType ?? '',
    itemStatus: i.item_status ?? i.itemStatus ?? '',
    poNo: i.po_no ?? i.poNo ?? '',
    poDue: i.po_due ?? i.poDue ?? '',
    weightKg: parseFloat(i.weight_kg ?? i.weightKg ?? 0),
    // A decoration (a logo) or an alteration is work done to a garment line,
    // not goods: never picked, held or shipped (backend JobItem.is_service).
    logoId: i.logo_id ?? i.logoId ?? null,
    // The proof is the logo's, held once for every job that carries it (F31).
    logoCode: i.logo_code ?? i.logoCode ?? '',
    logoProofStatus: i.logo_proof_status ?? i.logoProofStatus ?? null,
    appliesToItemId: i.applies_to_item_id ?? i.appliesToItemId ?? null,
    isService: (i.logo_id ?? i.logoId ?? null) != null || (i.applies_to_item_id ?? i.appliesToItemId ?? null) != null,
    // A charge (freight, a set-up, a fee): a stock code kept for money, not
    // goods (S2-05, backend JobItem.is_charge) — never picked or shipped.
    isCharge: !!(i.is_charge ?? i.isCharge),
  };
}

function normalizeComment(c) {
  return {
    id: c.id,
    date: c.date,
    time: c.time,
    initials: c.initials,
    authorName: c.author_name ?? c.authorName ?? '',
    status: c.status,
    inc: c.inc ?? false,
    isInternal: c.is_internal ?? c.isInternal ?? false,
    pinnedAt: c.pinned_at ?? c.pinnedAt ?? null,
    comment: c.comment,
  };
}

function normalizeInventory(i) {
  return {
    sku: i.sku,
    name: i.name,
    category: i.category,
    supplier: i.supplier,
    stock: i.stock ?? 0,
    committed_qty: i.committed_qty ?? 0,
    on_order_qty: i.on_order_qty ?? 0,
    weight_kg: parseFloat(i.weight_kg ?? 0),
    reorderLevel: i.min_stock ?? i.reorderLevel ?? 0,
    unitCost: parseFloat(i.unit_cost ?? i.unitCost ?? 0),
    unitPrice: parseFloat(i.sell_price ?? i.unitPrice ?? 0),
    location: i.location,
    status: i.status,
    // Jim2 detail fields
    item_type: i.item_type ?? 'Depleting',
    gl_group: i.gl_group ?? null,
    barcode: i.barcode ?? null,
    buy_unit: i.buy_unit ?? null,
    sell_unit: i.sell_unit ?? null,
    buy_tax_pct: i.buy_tax_pct ?? 10,
    sell_tax_pct: i.sell_tax_pct ?? 10,
    min_stock: i.min_stock ?? 0,
    // Jim2 Descriptions tab
    desc_extended: i.desc_extended ?? '',
    desc_web: i.desc_web ?? '',
    desc_care: i.desc_care ?? '',
  };
}

function normalizeCustomer(c) {
  return {
    id: c.id,
    name: c.name,
    contact: c.contact,
    email: c.email,
    phone: c.phone,
    mobile: c.mobile,
    address: c.address,
    abn: c.abn,
    accountType: c.account_type ?? c.accountType,
    paymentTerms: c.payment_terms ?? c.paymentTerms ?? 'Net 30',
    creditLimit: parseFloat(c.credit_limit ?? c.creditLimit ?? 0),
    creditHold: Boolean(c.credit_hold ?? c.creditHold ?? false),
    watchout: c.watchout ?? '',
    balance: parseFloat(c.balance ?? 0),
    totalSpent: parseFloat(c.ytd_sales ?? c.totalSpent ?? 0),
    accountManager: c.account_manager ?? c.accountManager,
    status: c.status,
  };
}

function normalizeSupplier(s) {
  return {
    code: s.id,
    name: s.name,
    contact: s.contact,
    email: s.email,
    phone: s.phone,
    address: s.address,
    paymentTerms: s.payment_terms ?? s.paymentTerms,
    currency: s.currency,
    status: s.status,
  };
}

function normalizePO(p) {
  return {
    id: p.id,
    supplier: p.supplier_name ?? p.supplier,
    supplierCode: p.supplier_id ?? p.supplierCode,
    status: p.status,
    date: p.order_date ?? p.date,
    expectedDate: p.expected_date ?? p.expectedDate,
    total: parseFloat(p.total ?? 0),
    notes: p.notes,
    items: (p.items ?? []).map(i => ({
      id: i.id,
      sku: i.sku,
      description: i.description,
      qtyOrdered: i.qty_ordered ?? i.qtyOrdered ?? 0,
      qtyReceived: i.qty_received ?? i.qtyReceived ?? 0,
      unitCost: parseFloat(i.unit_cost ?? i.unitCost ?? 0),
      total: parseFloat(i.total ?? 0),
    })),
  };
}

function normalizeMovement(m) {
  return {
    id: m.id,
    sku: m.sku,
    date: m.date,
    type: m.type,
    quantity: m.quantity,
    reference: m.reference,
    notes: m.notes,
  };
}

// ── Auth ─────────────────────────────────────────────────────────────────────

export const auth = {
  login: (username, password) =>
    request('/auth/login', { method: 'POST', body: { username, password } }),

  verify2fa: (code) =>
    request('/auth/verify-2fa', { method: 'POST', body: { code } }),

  setup2fa: () => request('/auth/setup-2fa', { method: 'POST' }),

  confirm2fa: (code) =>
    request('/auth/confirm-2fa', { method: 'POST', body: { code } }),

  // An admin with no second factor, between the password and going in: the
  // setup cookie from login (or change of password) opens only these two.
  setup2faAtSignIn: () => request('/auth/setup-2fa-at-sign-in', { method: 'POST' }),

  confirm2faAtSignIn: (code) =>
    request('/auth/confirm-2fa-at-sign-in', { method: 'POST', body: { code } }),

  logout: () => request('/auth/logout', { method: 'POST' }),

  me: () => request('/users/me'),

  changePassword: (current_password, new_password) =>
    request('/auth/change-password', { method: 'POST', body: { current_password, new_password } }),
};

// ── Jobs ─────────────────────────────────────────────────────────────────────

export const jobs = {
  list: (params = {}) => {
    const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v)).toString();
    return request(`/jobs${q ? `?${q}` : ''}`).then(r => r.map(normalizeJob));
  },

  get: (id) => request(`/jobs/${id}`).then(normalizeJob),

  // Lines to another open job of the same customer; the stock they reserve
  // goes with them, a garment takes its decoration
  // (docs/superpowers/specs/2026-11-08-move-lines.md).
  moveLines: (jobId, itemIds, toJobId) =>
    request(`/jobs/${jobId}/move-lines`, { method: 'POST', body: { item_ids: itemIds, to_job_id: toJobId } }),

  nextId: () => request('/jobs/next-id'),

  create: (data) => request('/jobs', { method: 'POST', body: {
    customer_id: data.customerId,
    customer_name: data.customer,
    status: data.status || 'QUOTE',
    invoice: data.invoice,
    date_in: data.dateIn,
    due: data.due,
    out: data.out,
    quote: data.quote,
    priority: data.priority || 'Normal',
    order_category: data.orderCategory || 'Normal',
    type: data.type || 'Normal',
    assigned_to: data.assignedTo,
    payment_method: data.paymentMethod || 'Account',
    shipping_address: data.shippingAddress,
    notes: data.notes,
    total_ex: data.subtotal || 0,
    tax: data.tax || 0,
    total_inc: data.total || 0,
    deposit: data.invoicePaid || 0,
    balance_due: data.balanceDue || 0,
    // Jim2 fields
    cust_ref: data.custRef,
    our_ref: data.ourRef,
    description: data.description,
    ship_to: data.shipTo,
    project_no: data.projectNo,
      item_no: data.itemNo || undefined,
    serial_no: data.serialNo,
    name_contact: data.nameContact,
    // Jim2 Sprint-2 fields
    price_level: data.priceLevel || null,
    acc_mgr: data.accMgr || null,
    invoice_desc: data.invoiceDesc || null,
    ex_job_ref: data.exJobRef || null,
    requested_by: data.requestedBy || null,
    lock_rate: data.lockRate || false,
    // ERP enhancement fields
    payment_status: data.paymentStatus || 'unpaid',
    commitment_date: data.commitmentDate || null,
    validity_date: data.validityDate || null,
    locked: data.locked || false,
    invoice_status: data.invoiceStatus || 'not_invoiced',
    proof_status: data.proofStatus || 'none',
    proof_notes: data.proofNotes || null,
    // Production fields
    branch: data.branch || 'HQ',
    ship_to_id: data.shipToId || null,
    fuel_levy: data.fuelLevy || 0,
    items: (data.items || []).map((i, idx) => ({
      sort: idx,
      display_type: i.displayType || 'product',
      description: i.description,
      sizes: i.sizes,
      stock_code: i.stockCode,
      decoration_type: i.decorationType || 'None',
      emb_code: i.embCode || '',
      trs_code: i.trsCode || '',
      dec_code: i.decCode || '',
      stitch_count: i.stitchCount ? parseInt(i.stitchCount) : null,
      color_count: i.colorCount ? parseInt(i.colorCount) : null,
      dec_position: i.decPosition || '',
      order_qty: i.order || 0,
      supply_qty: i.supply || 0,
      qty: i.qty || 0,
      b_ord: i.bOrd || 0,
      qty_pick: i.qtyPick || 0,
      qty_delivered: i.qtyDelivered || 0,
      qty_invoiced: i.qtyInvoiced || 0,
      weight_kg: i.weightKg || 0,
      purchase_price: i.purchasePrice || 0,
      margin: i.margin || 0,
      margin_percent: i.marginPercent || 0,
      discount: i.discount || 0,
      price_ex: i.priceEx || 0,
      price_inc: i.priceInc || 0,
      total: i.total || 0,
      hide: i.hide || false,
      tax_type: i.taxType || '',
      item_status: i.itemStatus || '',
      po_no: i.poNo || '',
      po_due: i.poDue || '',
      // The garment a decoration or alteration is done to: a saved line by its
      // id, a line sent in this same request by its position (F02, F19).
      applies_to_item_id: i.appliesToItemId ?? null,
      ...(i.appliesToLine != null ? { applies_to_line: i.appliesToLine } : {}),
    })),
  }}).then(normalizeJob),

  update: (id, data) => request(`/jobs/${id}`, {
    method: 'PATCH',
    headers: data.version != null ? { 'If-Match': String(data.version) } : undefined,
    body: {
    customer_id: data.customerId,
    customer_name: data.customer,
    date_in: data.dateIn,
    type: data.type,
    quote: data.quote,
    status: data.status,
    priority: data.priority,
    order_category: data.orderCategory,
    assigned_to: data.assignedTo,
    due: data.due,
    out: data.out,
    notes: data.notes,
    payment_method: data.paymentMethod,
    shipping_address: data.shippingAddress,
    invoice: data.invoice,
    total_ex: data.subtotal,
    tax: data.tax,
    total_inc: data.total,
    balance_due: data.balanceDue,
    cust_ref: data.custRef,
    our_ref: data.ourRef,
    description: data.description,
    ship_to: data.shipTo,
    project_no: data.projectNo,
    serial_no: data.serialNo,
    name_contact: data.nameContact,
    // Jim2 Sprint-2 fields
    price_level: data.priceLevel || null,
    acc_mgr: data.accMgr || null,
    invoice_desc: data.invoiceDesc || null,
    ex_job_ref: data.exJobRef || null,
    requested_by: data.requestedBy || null,
    lock_rate: data.lockRate || false,
    payment_status: data.paymentStatus,
    commitment_date: data.commitmentDate || null,
    validity_date: data.validityDate || null,
    locked: data.locked,
    invoice_status: data.invoiceStatus,
    proof_status: data.proofStatus,
    proof_notes: data.proofNotes || null,
    // Production fields
    branch: data.branch,
    ship_to_id: data.shipToId ?? undefined,
    fuel_levy: data.fuelLevy,
    items: data.items ? data.items.map((i, idx) => ({
      // Sent back so the server updates the existing row instead of replacing
      // it — line identity is referenced by order requirements and picking.
      id: i.id ?? undefined,
      sort: idx,
      display_type: i.displayType || 'product',
      description: i.description,
      sizes: i.sizes,
      stock_code: i.stockCode,
      decoration_type: i.decorationType || 'None',
      emb_code: i.embCode || '',
      trs_code: i.trsCode || '',
      dec_code: i.decCode || '',
      stitch_count: i.stitchCount ? parseInt(i.stitchCount) : null,
      color_count: i.colorCount ? parseInt(i.colorCount) : null,
      dec_position: i.decPosition || '',
      order_qty: i.order || 0,
      supply_qty: i.supply || 0,
      qty: i.qty || 0,
      b_ord: i.bOrd || 0,
      qty_pick: i.qtyPick || 0,
      qty_delivered: i.qtyDelivered || 0,
      qty_invoiced: i.qtyInvoiced || 0,
      weight_kg: i.weightKg || 0,
      purchase_price: i.purchasePrice || 0,
      margin: i.margin || 0,
      margin_percent: i.marginPercent || 0,
      discount: i.discount || 0,
      price_ex: i.priceEx || 0,
      price_inc: i.priceInc || 0,
      total: i.total || 0,
      hide: i.hide || false,
      tax_type: i.taxType || '',
      item_status: i.itemStatus || '',
      po_no: i.poNo || '',
      po_due: i.poDue || '',
      applies_to_item_id: i.appliesToItemId ?? null,
      ...(i.appliesToLine != null ? { applies_to_line: i.appliesToLine } : {}),
    })) : undefined,
  }}).then(normalizeJob),

  // allowNegativeStock is the deliberate acceptance of a short stock count when
  // invoicing. The server refuses with 409 unless it is set.
  // One request for the whole batch. Each job is judged on its own and the
  // response says which ones did not move and why.
  bulkStatus: (jobIds, status, { allowNegativeStock = false } = {}) =>
    request('/jobs/bulk-status', {
      method: 'POST',
      body: { job_ids: jobIds, status, allow_negative_stock: allowNegativeStock },
    }),

  // Jim2's "Change Jobs Date Due" on the job list (JIM24): one date for every
  // job selected. `due` is a YYYY-MM-DD day. Answers { changed, failed }.
  bulkDue: (jobIds, due) =>
    request('/jobs/bulk-due', { method: 'POST', body: { job_ids: jobIds, due } }),

  // Jim2's "Create Similar". Carries the order; leaves the source job's own
  // fulfilment behind. Overrides let a multi-site rollout point each copy at
  // the next address.
  duplicate: (id, overrides = {}) =>
    request(`/jobs/${id}/duplicate`, { method: 'POST', body: overrides }).then(normalizeJob),

  updateStatus: (id, status, { allowNegativeStock = false } = {}) =>
    request(`/jobs/${id}/status`, {
      method: 'POST',
      body: allowNegativeStock ? { status, allow_negative_stock: true } : { status },
    }).then(normalizeJob),

  // Jim2 Pick/Pack: persist per-line picked quantities.
  // picks: [{ item_id, qty_pick }] → { allPicked, job }
  pick: (id, picks) =>
    request(`/jobs/${id}/pick`, { method: 'POST', body: { picks } })
      .then(r => ({ allPicked: !!r.all_picked, job: normalizeJob(r.job) })),

  patchDue: (id, due) =>
    request(`/jobs/${id}`, { method: 'PATCH', body: { due } }).then(normalizeJob),

  // Picks every goods line of each job to what it supplies (Jim2 Auto Pick).
  // Each job is judged on its own: { jobs: [{ job_id, all_picked }], failed }.
  autoPick: (jobIds) => request('/jobs/auto-pick', { method: 'POST', body: { job_ids: jobIds } }),

  addComment: (id, comment, isInternal = false) =>
    request(`/jobs/${id}/comments`, { method: 'POST', body: { comment, is_internal: isInternal } }),

  // Pin a comment to the top of the job's trail, or let it go (Jim2 v4.6).
  pinComment: (id, commentId, pinned) =>
    request(`/jobs/${id}/comments/${commentId}/pin`, { method: 'POST', body: { pinned } }),

  toggleLock: (id, locked) =>
    request(`/jobs/${id}/lock`, { method: 'POST', body: { locked } }).then(normalizeJob),

  recordPayment: (id, amount, method) =>
    request(`/jobs/${id}/payment`, { method: 'POST', body: { amount, method } }).then(normalizeJob),

  orderRequirements: (type = 'garment') =>
    request(`/jobs/order-requirements?type=${type}`),

  dispatch: (id, data) =>
    request(`/jobs/${id}/dispatch`, { method: 'POST', body: {
      ship_via: data.shipVia,
      ship_ref: data.shipRef,
      cartons: data.cartons || 1,
      notes: data.notes || null,
      advance_status: data.advanceStatus || false,
      // A job that has gone already is refused unless this is a further
      // consignment (e.g. back-ordered sizes) — F22.
      again: !!data.again,
      // The browser's day, not the API's UTC one (B1-07).
      despatch_date: data.despatchDate || localDay(),
    }}).then(normalizeJob),

  unprint: (id) =>
    request(`/jobs/${id}/unprint`, { method: 'POST' }).then(normalizeJob),

  salesRegister: (params = {}) => {
    const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v)).toString();
    return request(`/jobs/sales-register${q ? `?${q}` : ''}`).then(r => ({
      jobs: r.jobs.map(normalizeJob),
      summary: r.summary,
    }));
  },

  delete: (id) => request(`/jobs/${id}`, { method: 'DELETE' }),
};

// ── Inventory ────────────────────────────────────────────────────────────────

export const inventory = {
  list: (params = {}) => {
    const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v)).toString();
    return request(`/inventory${q ? `?${q}` : ''}`).then(r => r.map(normalizeInventory));
  },

  get: (sku) => request(`/inventory/${sku}`).then(normalizeInventory),

  create: (data) => request('/inventory', { method: 'POST', body: {
    sku: data.sku,
    name: data.name,
    category: data.category,
    supplier: data.supplier,
    stock: data.stock || 0,
    min_stock: data.reorderLevel || 0,
    unit_cost: data.unitCost || 0,
    sell_price: data.unitPrice || 0,
    location: data.location,
    status: data.status || 'Active',
    weight_kg: data.weight_kg || 0,
  }}).then(normalizeInventory),

  update: (sku, data) => request(`/inventory/${sku}`, { method: 'PATCH', body: {
    name: data.name,
    category: data.category,
    supplier: data.supplier,
    min_stock: data.reorderLevel ?? data.min_stock,
    unit_cost: data.unitCost,
    sell_price: data.unitPrice,
    location: data.location,
    status: data.status,
    item_type: data.item_type,
    gl_group: data.gl_group,
    barcode: data.barcode,
    buy_unit: data.buy_unit,
    sell_unit: data.sell_unit,
    buy_tax_pct: data.buy_tax_pct,
    sell_tax_pct: data.sell_tax_pct,
    desc_extended: data.desc_extended,
    desc_web: data.desc_web,
    desc_care: data.desc_care,
    weight_kg: data.weight_kg,
  }}).then(normalizeInventory),

  adjust: (sku, adjustment, reason) =>
    request(`/inventory/${sku}/adjust`, { method: 'POST', body: { adjustment, reason } }).then(normalizeInventory),

  movements: (params = {}) => {
    const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v)).toString();
    return request(`/inventory/movements${q ? `?${q}` : ''}`).then(r => r.map(normalizeMovement));
  },

  autoReorder: () => request('/inventory/auto-reorder', { method: 'POST' }),

  transfer: (data) =>
    request('/inventory/transfer', { method: 'POST', body: {
      from_sku: data.fromSku,
      to_sku: data.toSku || null,
      quantity: data.quantity,
      from_location: data.fromLocation || null,
      to_location: data.toLocation || null,
      // Which branch the stock leaves and which it arrives at. Omitting these
      // made every transfer a same-branch move against HQ, whatever the user
      // picked, and moved nothing at the branch actually holding the stock.
      from_branch: data.fromBranch || 'HQ',
      to_branch: data.toBranch || null,
      reference: data.reference || null,
      notes: data.notes || null,
    }}),

  // Branch is not optional in practice: the server defaults to HQ, and a count
  // also claims any stock that has no branch yet — so a Melbourne count sent
  // without one sweeps every unlocated unit in the business into HQ.
  stocktake: (items, reference, method = 'Informed', branch = 'HQ') =>
    request('/inventory/stocktake', { method: 'POST', body: {
      reference: reference || null,
      method,
      branch,
      items: items.map(i => ({ sku: i.sku, counted_qty: i.countedQty, notes: i.notes || null })),
    }}),

  stockFlow: (params = {}) => {
    const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v)).toString();
    return request(`/inventory/stock-flow${q ? `?${q}` : ''}`);
  },

  delete: (sku) => request(`/inventory/${sku}`, { method: 'DELETE' }),
};

// ── Stock Module ─────────────────────────────────────────────────────────────

export const stock = {
  // Every slotted bin in a branch, for the 3D warehouse map.
  binMap: (branch) =>
    request(`/inventory/bin-map?branch=${encodeURIComponent(branch)}`),
  // Slot a product into a box and add stock to it, in one transaction.
  putAway: (body) =>
    request('/inventory/bin-map/put-away', { method: 'POST', body }),
  locations: (sku) =>
    request(`/inventory/${encodeURIComponent(sku)}/locations`),

  addLocation: (sku, data) =>
    request(`/inventory/${encodeURIComponent(sku)}/locations`, { method: 'POST', body: data }),

  updateLocation: (sku, branch, data) =>
    request(`/inventory/${encodeURIComponent(sku)}/locations/${encodeURIComponent(branch)}`, { method: 'PATCH', body: data }),

  deleteLocation: (sku, branch) =>
    request(`/inventory/${encodeURIComponent(sku)}/locations/${encodeURIComponent(branch)}`, { method: 'DELETE' }),

  history: (sku) =>
    request(`/inventory/${encodeURIComponent(sku)}/history`),

  pricing: (sku) =>
    request(`/inventory/${encodeURIComponent(sku)}/pricing`),

  updateCost: (sku, data) =>
    request(`/inventory/${encodeURIComponent(sku)}/pricing/cost`, { method: 'PUT', body: data }),

  addPriceLevel: (sku, data) =>
    request(`/inventory/${encodeURIComponent(sku)}/pricing/levels`, { method: 'POST', body: data }),

  updatePriceLevel: (sku, id, data) =>
    request(`/inventory/${encodeURIComponent(sku)}/pricing/levels/${id}`, { method: 'PUT', body: data }),

  deletePriceLevel: (sku, id) =>
    request(`/inventory/${encodeURIComponent(sku)}/pricing/levels/${id}`, { method: 'DELETE' }),

  transactions: (sku, params = {}) =>
    request(`/inventory/${encodeURIComponent(sku)}/transactions?limit=${params.limit || 100}&offset=${params.offset || 0}`),

  committed: (sku) =>
    request(`/inventory/${encodeURIComponent(sku)}/committed`),

  stats: (sku) =>
    request(`/inventory/${encodeURIComponent(sku)}/stats`),

  // Per-branch positions reconciled against the item total — `unlocated` is
  // on-hand that predates location tracking and has no branch yet.
  locationSummary: (sku) =>
    request(`/inventory/${encodeURIComponent(sku)}/location-summary`),

  vendors: (sku) =>
    request(`/inventory/${encodeURIComponent(sku)}/vendors`),

  buying: (sku) =>
    request(`/inventory/${encodeURIComponent(sku)}/buying`),

  sales: (sku) =>
    request(`/inventory/${encodeURIComponent(sku)}/sales`),
};

// ── Rack sections (racking marked for a company, on the warehouse map) ───────

export const rackSections = {
  list: (branch) => request(`/rack-sections?branch=${encodeURIComponent(branch)}`),
  // `from_bin` and `to_bin` are opposite corners on one rack face, in either order.
  create: (body) => request('/rack-sections', { method: 'POST', body }),
  remove: (id) => request(`/rack-sections/${encodeURIComponent(id)}`, { method: 'DELETE' }),
};

// ── AI Assistant ─────────────────────────────────────────────────────────────

export const ai = {
  chat: (message, context) =>
    request('/ai/chat', { method: 'POST', body: { message, context } }),
  status: () => request('/ai/status'),
};

// ── Customers ────────────────────────────────────────────────────────────────

export const customers = {
  // The backend has served these since the ship-to work; nothing on this side
  // ever asked for them, so a customer's sites were unreachable from the app.
  shipTos: (customerId) => request(`/customers/${customerId}/ship-tos`),
  // A site's code is set once; edits change the rest. A site jobs deliver to
  // is refused deletion (409, saying how many jobs).
  createShipTo: (customerId, site) =>
    request(`/customers/${customerId}/ship-tos`, { method: 'POST', body: site }),
  updateShipTo: (customerId, siteId, site) =>
    request(`/customers/${customerId}/ship-tos/${siteId}`, { method: 'PATCH', body: site }),
  deleteShipTo: (customerId, siteId) =>
    request(`/customers/${customerId}/ship-tos/${siteId}`, { method: 'DELETE' }),
  list: (params = {}) => {
    const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v)).toString();
    return request(`/customers${q ? `?${q}` : ''}`).then(r => r.map(normalizeCustomer));
  },

  create: (data) => request('/customers', { method: 'POST', body: {
    id: data.id || `CUST${Date.now()}`,
    name: data.name,
    contact: data.contact,
    email: data.email,
    phone: data.phone,
    mobile: data.mobile,
    address: data.address,
    abn: data.abn,
    account_type: data.accountType || 'Account',
    payment_terms: data.paymentTerms || 'Net 30',
    credit_limit: data.creditLimit || 0,
    account_manager: data.accountManager,
    watchout: data.watchout || null,
    status: 'Active',
  }}).then(normalizeCustomer),

  update: (id, data) => request(`/customers/${id}`, { method: 'PATCH', body: {
    name: data.name,
    contact: data.contact,
    email: data.email,
    phone: data.phone,
    mobile: data.mobile,
    address: data.address,
    abn: data.abn,
    account_type: data.accountType,
    payment_terms: data.paymentTerms,
    credit_limit: data.creditLimit,
    credit_hold: data.creditHold,
    watchout: data.watchout ?? undefined,
    account_manager: data.accountManager,
    status: data.status,
  }}).then(normalizeCustomer),

  delete: (id) => request(`/customers/${id}`, { method: 'DELETE' }),

  // One remittance paying several invoices. Without allocations, the server
  // pays the customer's oldest invoices first; it must all be allocated.
  recordRemittance: (customerId, { amount, method, reference, receivedDate, allocations }) =>
    request(`/customers/${customerId}/remittances`, { method: 'POST', body: {
      amount,
      method: method || 'EFT',
      reference: reference || null,
      received_date: receivedDate || null,
      ...(allocations ? { allocations: allocations.map(a => ({ job_id: a.jobId, amount: a.amount })) } : {}),
    }}),
};

// ── Logos ────────────────────────────────────────────────────────────────────
// A customer's logo, held once: method, stitch count, price and cost per
// application, who does it (in-house or a named decorator), and its proof.

const normalizeLogo = (g) => ({
  id: g.id,
  code: g.code,
  customerId: g.customer_id ?? null,
  name: g.name ?? '',
  decorationType: g.decoration_type ?? '',
  position: g.position ?? '',
  stitchCount: g.stitch_count ?? null,
  colorCount: g.color_count ?? null,
  priceEx: parseFloat(g.price_ex ?? 0),
  costEx: parseFloat(g.cost_ex ?? 0),
  madeBy: g.made_by ?? 'in_house',
  supplierId: g.supplier_id ?? null,
  proofStatus: g.proof_status ?? 'none',
  proofNotes: g.proof_notes ?? '',
  approvedBy: g.approved_by ?? null,
  isActive: g.is_active ?? true,
  jobs: g.jobs ?? [],
});

// Only the fields the caller names, so an edit of the price never sends the
// stitch count back (a changed stitch count reopens the logo's proof, F31).
const logoChanges = (data) => {
  const body = {};
  if ('position' in data) body.position = data.position || null;
  if ('stitchCount' in data) body.stitch_count = data.stitchCount === '' || data.stitchCount == null ? null : Number(data.stitchCount);
  if ('priceEx' in data) body.price_ex = Number(data.priceEx) || 0;
  if ('costEx' in data) body.cost_ex = Number(data.costEx) || 0;
  if ('madeBy' in data) body.made_by = data.madeBy;
  if ('supplierId' in data) body.supplier_id = data.supplierId || null;
  if ('isActive' in data) body.is_active = Boolean(data.isActive);
  return body;
};

export const logos = {
  // Active logos only, unless asked: an inactive one is not applied to new lines.
  list: (customerId, { includeInactive = false } = {}) => {
    const q = new URLSearchParams();
    if (customerId) q.set('customer_id', customerId);
    if (includeInactive) q.set('include_inactive', 'true');
    const qs = q.toString();
    return request(`/logos${qs ? `?${qs}` : ''}`).then(r => r.map(normalizeLogo));
  },
  update: (id, data) => request(`/logos/${id}`, { method: 'PATCH', body: logoChanges(data) }).then(normalizeLogo),
  create: (data) => request('/logos', { method: 'POST', body: {
    code: data.code,
    customer_id: data.customerId || null,
    name: data.name || null,
    decoration_type: data.decorationType,
    position: data.position || null,
    stitch_count: data.stitchCount === '' || data.stitchCount == null ? null : Number(data.stitchCount),
    price_ex: Number(data.priceEx) || 0,
    cost_ex: Number(data.costEx) || 0,
    made_by: data.madeBy || 'in_house',
    supplier_id: data.madeBy === 'subcontract' ? (data.supplierId || null) : null,
  }}).then(normalizeLogo),
  proof: (id, status, notes) =>
    request(`/logos/${id}/proof`, { method: 'POST', body: { status, notes: notes || null } }).then(normalizeLogo),
};

// ── Documents printed by the server ──────────────────────────────────────────

export const documents = {
  // One PDF for many jobs — delivery notes, ship labels or job labels, a page
  // (or label) each. Opened in a new tab: the session cookie goes with it.
  jobsUrl: (type, jobIds) =>
    `${BASE}/job-documents?${new URLSearchParams([['type', type], ...jobIds.map(id => ['job_id', id])])}`,
};

// ── Suppliers ────────────────────────────────────────────────────────────────

export const suppliers = {
  list: () => request('/suppliers').then(r => r.map(normalizeSupplier)),

  create: (data) => request('/suppliers', { method: 'POST', body: {
    id: data.code || `SUP${Date.now()}`,
    name: data.name,
    contact: data.contact,
    email: data.email,
    phone: data.phone,
    address: data.address,
    payment_terms: data.paymentTerms,
    currency: data.currency || 'AUD',
    status: data.status || 'Active',
  }}).then(normalizeSupplier),

  update: (code, data) => request(`/suppliers/${code}`, { method: 'PATCH', body: {
    name: data.name,
    contact: data.contact,
    email: data.email,
    phone: data.phone,
    address: data.address,
    payment_terms: data.paymentTerms,
    currency: data.currency,
    status: data.status,
  }}).then(normalizeSupplier),

  delete: (id) => request(`/suppliers/${id}`, { method: 'DELETE' }),
};

// ── Purchase Orders ───────────────────────────────────────────────────────────

export const purchaseOrders = {
  // Jim2's "Auto Create Purchase Orders" from the job list (JIM24): one PO per
  // supplier for the selected jobs' short lines. Answers { created: [{ id,
  // supplier_name, items }], skipped: [{ job_id, sku, reason }] }.
  fromJobs: (jobIds) =>
    request('/purchase-orders/from-jobs', { method: 'POST', body: { job_ids: jobIds } }),
  list: (params = {}) => {
    const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v)).toString();
    return request(`/purchase-orders${q ? `?${q}` : ''}`).then(r => r.map(normalizePO));
  },

  create: (data) => request('/purchase-orders', { method: 'POST', body: {
    id: data.id || `PO-${Date.now()}`,
    supplier_id: data.supplierCode,
    supplier_name: data.supplier,
    status: 'Draft',
    order_date: data.date,
    expected_date: data.expectedDate,
    notes: data.notes,
    items: (data.items || []).map(i => ({
      sku: i.sku,
      description: i.description,
      qty_ordered: i.quantity || i.qtyOrdered || 0,
      unit_cost: i.unitPrice || i.unitCost || 0,
      total: i.total || 0,
    })),
  }}).then(normalizePO),

  updateStatus: (id, status) =>
    request(`/purchase-orders/${id}`, { method: 'PATCH', body: { status } }).then(normalizePO),

  receive: (id, items) =>
    request(`/purchase-orders/${id}/receive`, { method: 'POST', body: { items } }).then(normalizePO),

  // The order as the supplier is sent it, and sending it: emailing a Draft
  // makes it Sent. The supplier's own address unless another is given.
  pdfUrl: (id) => `${BASE}/purchase-orders/${encodeURIComponent(id)}/pdf`,
  email: (id, { toEmail, cc, message } = {}) =>
    request(`/purchase-orders/${encodeURIComponent(id)}/email`, { method: 'POST', body: {
      to_email: toEmail || null,
      cc: cc || null,
      message: message || null,
    }}),

  createFromRequirements: (data) => request('/purchase-orders/from-requirements', { method: 'POST', body: {
    id: data.id,
    supplier_id: data.supplierCode || null,
    supplier_name: data.supplier || null,
    expected_date: data.expectedDate || null,
    notes: data.notes || null,
    requirements: data.requirements,
  }}).then(normalizePO),

  nextId: () => request('/purchase-orders/next-id'),

  fromBackOrders: (data) => request('/purchase-orders/from-back-orders', { method: 'POST', body: {
    id: data.id,
    supplier_id: data.supplierCode || null,
    supplier_name: data.supplier || null,
    expected_date: data.expectedDate || null,
    notes: data.notes || null,
    items: (data.items || []).map(i => ({
      sku: i.sku,
      description: i.description,
      qty: i.qty,
      unit_cost: i.unitCost,
      job_ids: i.jobIds || [],
    })),
  }}).then(normalizePO),

  delete: (id) => request(`/purchase-orders/${id}`, { method: 'DELETE' }),
};

// ── Supplier Price Lists ──────────────────────────────────────────────────────

export const supplierPriceLists = {
  list: (supplierId) => request(`/suppliers/${supplierId}/price-list`),

  create: (supplierId, data) => request(`/suppliers/${supplierId}/price-list`, { method: 'POST', body: {
    sku: data.sku,
    description: data.description,
    unit_cost: data.unitCost,
    min_qty: data.minQty || 1,
    currency: data.currency || 'AUD',
    lead_time_days: data.leadTimeDays || null,
    valid_from: data.validFrom || null,
    valid_to: data.validTo || null,
    notes: data.notes || null,
  }}),

  update: (supplierId, itemId, data) => request(`/suppliers/${supplierId}/price-list/${itemId}`, { method: 'PATCH', body: {
    description: data.description,
    unit_cost: data.unitCost,
    min_qty: data.minQty,
    currency: data.currency,
    lead_time_days: data.leadTimeDays,
    valid_from: data.validFrom,
    valid_to: data.validTo,
    notes: data.notes,
  }}),

  delete: (supplierId, itemId) => request(`/suppliers/${supplierId}/price-list/${itemId}`, { method: 'DELETE' }),
};

// ── Goods Receipts ────────────────────────────────────────────────────────────

function normalizeGR(gr) {
  return {
    id: gr.id,
    poId: gr.po_id,
    supplierId: gr.supplier_id,
    supplierName: gr.supplier_name,
    receivedDate: gr.received_date,
    reference: gr.reference,
    status: gr.status,
    notes: gr.notes,
    createdBy: gr.created_by,
    createdAt: gr.created_at,
    lines: (gr.lines || []).map(ln => ({
      id: ln.id,
      sku: ln.sku,
      description: ln.description,
      qtyExpected: ln.qty_expected || 0,
      qtyReceived: ln.qty_received || 0,
      unitCost: parseFloat(ln.unit_cost || 0),
      condition: ln.condition || 'Good',
      notes: ln.notes,
      poItemId: ln.po_item_id ?? null,
    })),
    charges: (gr.charges || []).map(c => ({
      id: c.id,
      description: c.description,
      amount: parseFloat(c.amount || 0),
      basis: c.basis || 'value',
    })),
    landedTotal: parseFloat(gr.landed_total || 0),
  };
}

export const goodsReceipts = {
  list: (params = {}) => {
    const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v)).toString();
    return request(`/goods-receipts${q ? `?${q}` : ''}`).then(r => r.map(normalizeGR));
  },

  get: (id) => request(`/goods-receipts/${id}`).then(normalizeGR),

  create: (data) => request('/goods-receipts', { method: 'POST', body: {
    po_id: data.poId || null,
    supplier_id: data.supplierId || null,
    supplier_name: data.supplierName || null,
    // Where the goods physically landed. Omitting it silently shelved every
    // delivery at the server's default branch.
    branch: data.branch || 'HQ',
    received_date: data.receivedDate,
    reference: data.reference || null,
    notes: data.notes || null,
    lines: (data.lines || []).map(ln => ({
      sku: ln.sku,
      description: ln.description || null,
      qty_expected: ln.qtyExpected || 0,
      qty_received: ln.qtyReceived || 0,
      unit_cost: ln.unitCost || 0,
      condition: ln.condition || 'Good',
      notes: ln.notes || null,
      // Which PO line this is: without it the server credits the first open
      // line of the SKU, which on a PO bought for several jobs fills the wrong job (F18).
      po_item_id: ln.poItemId ?? null,
    })),
    // Landed costs (freight/duty/customs) — apportioned into COG on accept.
    charges: (data.charges || [])
      .filter(c => c.description && Number(c.amount) > 0)
      .map(c => ({
        description: c.description,
        amount: Number(c.amount) || 0,
        basis: c.basis === 'qty' ? 'qty' : 'value',
      })),
  }}).then(normalizeGR),

  update: (id, data) => request(`/goods-receipts/${id}`, { method: 'PATCH', body: {
    status: data.status,
    reference: data.reference,
    notes: data.notes,
    received_date: data.receivedDate,
  }}).then(normalizeGR),

  accept: (id) => request(`/goods-receipts/${id}/accept`, { method: 'POST' }).then(normalizeGR),
  reject: (id) => request(`/goods-receipts/${id}/reject`, { method: 'POST' }).then(normalizeGR),
  delete: (id) => request(`/goods-receipts/${id}`, { method: 'DELETE' }),
};

// ── Open Freight ─────────────────────────────────────────────────────────────

function normalizeParcel(p) {
  return {
    id: p.id,
    name: p.name,
    parcelType: p.parcel_type ?? '',
    service: p.service ?? '',
    carrierCode: p.carrier_code ?? '',
    maxWeightKg: parseFloat(p.max_weight_kg ?? 0),
    lengthCm: parseFloat(p.length_cm ?? 0),
    widthCm: parseFloat(p.width_cm ?? 0),
    heightCm: parseFloat(p.height_cm ?? 0),
    rate: parseFloat(p.rate ?? 0),
    notes: p.notes ?? '',
  };
}

function normalizeAccount(a) {
  return {
    accountNumber: a.account_number ?? '',
    accountName: a.account_name ?? '',
    depot: a.depot ?? '',
    contactName: a.contact_name ?? '',
    contactPhone: a.contact_phone ?? '',
    contactEmail: a.contact_email ?? '',
    apiKeySet: a.api_key_set ?? false,
    apiKey: '',
    notes: a.notes ?? '',
  };
}

export const openFreight = {
  getAccount: () => request('/open-freight/account').then(normalizeAccount),

  saveAccount: (data) => request('/open-freight/account', { method: 'PUT', body: {
    account_number: data.accountNumber,
    account_name: data.accountName,
    depot: data.depot,
    contact_name: data.contactName,
    contact_phone: data.contactPhone,
    contact_email: data.contactEmail,
    ...(data.apiKey ? { api_key: data.apiKey } : {}),
    notes: data.notes,
  }}).then(normalizeAccount),

  listParcels: () => request('/open-freight/parcels').then(r => r.map(normalizeParcel)),

  createParcel: (data) => request('/open-freight/parcels', { method: 'POST', body: {
    name: data.name,
    parcel_type: data.parcelType,
    service: data.service,
    carrier_code: data.carrierCode,
    max_weight_kg: data.maxWeightKg || null,
    length_cm: data.lengthCm || null,
    width_cm: data.widthCm || null,
    height_cm: data.heightCm || null,
    rate: data.rate || null,
    notes: data.notes,
  }}).then(normalizeParcel),

  updateParcel: (id, data) => request(`/open-freight/parcels/${id}`, { method: 'PATCH', body: {
    name: data.name,
    parcel_type: data.parcelType,
    service: data.service,
    carrier_code: data.carrierCode,
    max_weight_kg: data.maxWeightKg || null,
    length_cm: data.lengthCm || null,
    width_cm: data.widthCm || null,
    height_cm: data.heightCm || null,
    rate: data.rate || null,
    notes: data.notes,
  }}).then(normalizeParcel),

  deleteParcel: (id) => request(`/open-freight/parcels/${id}`, { method: 'DELETE' }),
};

// ── Card Files ────────────────────────────────────────────────────────────────

function normalizeCardFile(c) {
  return {
    shipCode: c.ship_code,
    customerCode: c.customer_code,
    group: (c.ship_code || '').split('.')[0],
    companyName: c.company_name ?? '',
    contactName: c.contact_name ?? '',
    address1: c.address1 ?? '',
    address2: c.address2 ?? '',
    suburb: c.suburb ?? '',
    state: c.state ?? '',
    postcode: c.postcode ?? '',
    country: c.country ?? 'AU',
    phone: c.phone ?? '',
    email: c.email ?? '',
    notes: c.notes ?? '',
    createdAt: c.created_at,
  };
}

export const cardFiles = {
  list: (params = {}) => {
    const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v)).toString();
    return request(`/card-files${q ? `?${q}` : ''}`).then(r => r.map(normalizeCardFile));
  },

  get: (shipCode) => request(`/card-files/${encodeURIComponent(shipCode)}`).then(normalizeCardFile),

  create: (data) => request('/card-files', { method: 'POST', body: {
    ship_code: data.shipCode,
    customer_code: data.customerCode,
    company_name: data.companyName,
    contact_name: data.contactName,
    address1: data.address1,
    address2: data.address2,
    suburb: data.suburb,
    state: data.state,
    postcode: data.postcode,
    country: data.country || 'AU',
    phone: data.phone,
    email: data.email,
    notes: data.notes,
  }}).then(normalizeCardFile),

  update: (shipCode, data) => request(`/card-files/${encodeURIComponent(shipCode)}`, { method: 'PATCH', body: {
    customer_code: data.customerCode,
    company_name: data.companyName,
    contact_name: data.contactName,
    address1: data.address1,
    address2: data.address2,
    suburb: data.suburb,
    state: data.state,
    postcode: data.postcode,
    country: data.country,
    phone: data.phone,
    email: data.email,
    notes: data.notes,
  }}).then(normalizeCardFile),

  delete: (shipCode) => request(`/card-files/${encodeURIComponent(shipCode)}`, { method: 'DELETE' }),
};

// ── Reports ───────────────────────────────────────────────────────────────────

export const reports = {
  salesSummary: (params = {}) => {
    const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v)).toString();
    return request(`/reports/sales-summary${q ? `?${q}` : ''}`);
  },
  gst: (params = {}) => {
    const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v)).toString();
    return request(`/reports/gst${q ? `?${q}` : ''}`);
  },
  agedReceivables: (params = {}) => {
    const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v)).toString();
    return request(`/reports/aged-receivables${q ? `?${q}` : ''}`);
  },
  inventoryValuation: () => request('/reports/inventory-valuation'),
  jobProfitability: (params = {}) => {
    const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v)).toString();
    return request(`/reports/job-profitability${q ? `?${q}` : ''}`);
  },
  onTimeDelivery: (params = {}) => {
    const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v)).toString();
    return request(`/reports/on-time-delivery${q ? `?${q}` : ''}`);
  },
  backOrders: () => request('/reports/back-orders'),
  decorationPerformance: (params = {}) => {
    const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v)).toString();
    return request(`/reports/decoration-performance${q ? `?${q}` : ''}`);
  },
  agedPayables: (params = {}) => {
    const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v)).toString();
    return request(`/reports/aged-payables${q ? `?${q}` : ''}`);
  },
  customerStatement: (customerId, params = {}) => {
    const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v)).toString();
    return request(`/reports/customers/${customerId}/statement${q ? `?${q}` : ''}`);
  },
};

// ── Analytics ─────────────────────────────────────────────────────────────────

export const analytics = {
  getOverview: () => request('/analytics/overview'),
  getForecast: () => request('/analytics/forecast'),
  getDso: () => request('/analytics/dso'),
  getAbc: () => request('/analytics/abc'),
  getChurn: () => request('/analytics/churn'),
  getMargins: () => request('/analytics/margins'),
  getTurnaround: () => request('/analytics/turnaround'),
  getSeasonality: () => request('/analytics/seasonality'),
  getAnomalies: () => request('/analytics/anomalies'),
};


// ── Accounts Payable ──────────────────────────────────────────────────────────

function normalizeBill(b) {
  return {
    id: b.id,
    supplierId: b.supplier_id,
    supplierName: b.supplier_name ?? '',
    poId: b.po_id,
    billNumber: b.bill_number ?? '',
    billDate: b.bill_date ?? '',
    dueDate: b.due_date ?? '',
    description: b.description ?? '',
    amountEx: parseFloat(b.amount_ex ?? 0),
    tax: parseFloat(b.tax ?? 0),
    amountInc: parseFloat(b.amount_inc ?? 0),
    status: b.status ?? 'pending',
    paidDate: b.paid_date ?? '',
    paidAmount: parseFloat(b.paid_amount ?? 0),
    // Still owed: the bill's total less every payment recorded against it.
    outstanding: parseFloat(b.outstanding ?? (b.amount_inc ?? 0) - (b.paid_amount ?? 0)),
    // Against a PO: what was ordered, what arrived against it, and whether the bills come to that.
    poMatch: b.po_match ? {
      orderedInc: parseFloat(b.po_match.ordered_inc ?? 0),
      receivedInc: parseFloat(b.po_match.received_inc ?? 0),
      billedInc: parseFloat(b.po_match.billed_inc ?? 0),
      difference: parseFloat(b.po_match.difference ?? 0),
      matches: !!b.po_match.matches,
    } : null,
    payments: (b.payments ?? []).map(p => ({
      id: p.id,
      amount: parseFloat(p.amount ?? 0),
      paidDate: p.paid_date ?? '',
      reference: p.reference ?? '',
      paidBy: p.paid_by ?? '',
    })),
    notes: b.notes ?? '',
    accountId: b.account_id ?? null,
    // A credit note applied against one of the supplier's bills (S2-09).
    appliedToBillId: b.applied_to_bill_id ?? null,
    appliedToBillNumber: b.applied_to_bill_number ?? null,
    createdAt: b.created_at,
  };
}

// ── General ledger ───────────────────────────────────────────────────────────

const ledgerQuery = (params) => {
  const q = new URLSearchParams(
    Object.entries(params).filter(([, v]) => v != null && v !== ''),
  ).toString();
  return q ? `?${q}` : '';
};

export const accounting = {
  accounts: (asAt) => request(`/accounting/accounts${ledgerQuery({ as_at: asAt })}`),
  // What a bill can be coded to — readable by staff, no balances.
  accountOptions: () => request('/accounting/accounts/options'),
  createAccount: (data) => request('/accounting/accounts', { method: 'POST', body: data }),
  updateAccount: (id, data) => request(`/accounting/accounts/${id}`, { method: 'PATCH', body: data }),

  journals: (params = {}) => request(`/accounting/journals${ledgerQuery(params)}`),
  journal: (id) => request(`/accounting/journals/${id}`),
  postJournal: (data) => request('/accounting/journals', { method: 'POST', body: data }),
  reverseJournal: (id, reason) =>
    request(`/accounting/journals/${id}/reverse`, { method: 'POST', body: { reason: reason || null } }),

  trialBalance: (asAt) => request(`/accounting/reports/trial-balance${ledgerQuery({ as_at: asAt })}`),
  profitLoss: (from, to) =>
    request(`/accounting/reports/profit-loss${ledgerQuery({ date_from: from, date_to: to })}`),
  balanceSheet: (asAt) => request(`/accounting/reports/balance-sheet${ledgerQuery({ as_at: asAt })}`),
  generalLedger: (accountId, from, to) =>
    request(`/accounting/reports/general-ledger/${accountId}${ledgerQuery({ date_from: from, date_to: to })}`),
  bas: (from, to) => request(`/accounting/reports/bas${ledgerQuery({ date_from: from, date_to: to })}`),

  health: () => request('/accounting/health'),
  lockDate: () => request('/accounting/lock-date'),
  setLockDate: (value) =>
    request('/accounting/lock-date', { method: 'PUT', body: { lock_date: value || null } }),
  backfill: () => request('/accounting/backfill', { method: 'POST' }),

  // A period's invoices and credit notes as Xero's import CSV: the file's text
  // and how many rows it has (0 when nothing is dated in the range).
  xeroSales: async ({ from, to, accountCode }) => {
    const res = await request(
      `/accounting/xero/sales.csv${ledgerQuery({ date_from: from, date_to: to, account_code: accountCode })}`,
      { raw: true },
    );
    return { csv: await res.text(), rows: Number(res.headers.get('X-Row-Count') ?? 0) };
  },
};

export const supplierBills = {
  list: (params = {}) => {
    const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v != null && v !== '')).toString();
    return request(`/ap/bills${q ? `?${q}` : ''}`).then(r => r.map(normalizeBill));
  },

  get: (id) => request(`/ap/bills/${id}`).then(normalizeBill),

  create: (data) => request('/ap/bills', { method: 'POST', body: {
    supplier_id: data.supplierId || null,
    supplier_name: data.supplierName || null,
    po_id: data.poId || null,
    bill_number: data.billNumber || null,
    bill_date: data.billDate || null,
    due_date: data.dueDate || null,
    description: data.description || null,
    amount_ex: data.amountEx || 0,
    tax: data.tax || 0,
    amount_inc: data.amountInc || 0,
    status: data.status || 'pending',
    notes: data.notes || null,
    account_id: data.accountId || null,
  }}).then(normalizeBill),

  update: (id, data) => request(`/ap/bills/${id}`, { method: 'PATCH', body: {
    supplier_id: data.supplierId,
    supplier_name: data.supplierName,
    po_id: data.poId,
    bill_number: data.billNumber,
    bill_date: data.billDate,
    due_date: data.dueDate,
    description: data.description,
    amount_ex: data.amountEx,
    tax: data.tax,
    amount_inc: data.amountInc,
    status: data.status,
    notes: data.notes,
    // Sent only when the caller named it, so a partial update — a status change,
    // say — cannot wipe the account. When named, null is sent as null: that is
    // how a bill goes back to "decide by kind".
    ...('accountId' in data ? { account_id: data.accountId ?? null } : {}),
  }}).then(normalizeBill),

  // Records one payment — added to what is already paid. A bill is 'paid' once
  // its payments cover it.
  pay: (id, paidAmount, paidDate, reference) => request(`/ap/bills/${id}/pay`, { method: 'POST', body: {
    paid_amount: paidAmount,
    paid_date: paidDate || null,
    reference: reference || null,
  }}).then(normalizeBill),

  deletePayment: (id, paymentId) =>
    request(`/ap/bills/${id}/payments/${paymentId}`, { method: 'DELETE' }).then(normalizeBill),

  // A credit note (a bill below zero) is applied to one of the supplier's
  // bills, never paid; answers with that bill, now owed that much less.
  applyCredit: (creditId, billId) =>
    request(`/ap/bills/${creditId}/apply`, { method: 'POST', body: { bill_id: billId } }).then(normalizeBill),

  delete: (id) => request(`/ap/bills/${id}`, { method: 'DELETE' }),

  summary: () => request('/ap/summary'),
};

// ── Email ─────────────────────────────────────────────────────────────────────

export const email = {
  send: (data) => request('/email/send', { method: 'POST', body: data }),
  log: (params = {}) => {
    const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v)).toString();
    return request(`/email/log${q ? `?${q}` : ''}`);
  },
};

// ── Settings ──────────────────────────────────────────────────────────────────

export const settings = {
  getCompany: () => request('/settings/company'),
  updateCompany: (data) => request('/settings/company', { method: 'PUT', body: data }),
  testSmtp: () => request('/settings/smtp-test', { method: 'POST' }),
};

// ── Document templates ──────────────────────────────────────────────────────
// The designed layout of each printed document. `list` returns a map keyed by
// document type; a type that is absent has never been edited, and the client
// falls back to the built-in default rather than to an empty page.

export const documentTemplates = {
  list: () => request('/document-templates'),
  save: (docType, template) =>
    request(`/document-templates/${docType}`, {
      method: 'PUT',
      body: { name: template.name, spec: template },
    }),
  reset: (docType) => request(`/document-templates/${docType}`, { method: 'DELETE' }),
};

// ── Users ─────────────────────────────────────────────────────────────────────

export const users = {
  list: () => request('/users'),
  // What each role can do, counted from the gates on the server's own routes.
  access: () => request('/users/access'),
  // The signed-in person's own role: its column of that table, and every
  // route ("METHOD /path") the role may call.
  myAccess: () => request('/users/me/access'),
  create: (data) => request('/users', { method: 'POST', body: data }),
  update: (id, data) => request(`/users/${id}`, { method: 'PATCH', body: data }),
  delete: (id) => request(`/users/${id}`, { method: 'DELETE' }),
  // clear2fa is opt-in: resetting a password no longer removes the second
  // factor as a side effect, so recovering a lost authenticator has to say so.
  resetPassword: (id, newPassword, clear2fa = false) =>
    request(`/users/${id}/reset-password`, { method: 'POST', body: { new_password: newPassword, clear_2fa: clear2fa } }),
  // A lost phone: the second factor alone, never one's own. Answers the account.
  resetTwoFactor: (id) => request(`/users/${id}/reset-2fa`, { method: 'POST' }),
};

// ── Data Import ───────────────────────────────────────────────────────────────

async function uploadCSV(path, file) {
  const form = new FormData();
  form.append('file', file);
  const res = await fetch(`${BASE}${path}`, {
    method: 'POST',
    credentials: 'include',
    body: form,
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    if (res.status === 401) window.dispatchEvent(new Event('auth:logout'));
    throw new Error(errorMessage(err.detail, res.status, `Upload failed: ${res.status}`));
  }
  return res.json();
}

// ── Styles / Variant Matrix ───────────────────────────────────────────────────

export const styles = {
  list: (params = {}) => {
    const q = new URLSearchParams();
    if (params.search) q.set('search', params.search);
    if (params.category) q.set('category', params.category);
    if (params.brand) q.set('brand', params.brand);
    if (params.season) q.set('season', params.season);
    if (params.active_only === false) q.set('active_only', 'false');
    return request(`/styles?${q}`);
  },
  meta: () => request('/styles/meta'),
  get: (id) => request(`/styles/${id}`),
  create: (data) => request('/styles', { method: 'POST', body: data }),
  update: (id, data) => request(`/styles/${id}`, { method: 'PUT', body: data }),
  delete: (id) => request(`/styles/${id}`, { method: 'DELETE' }),
  generateSkus: (id) => request(`/styles/${id}/generate-skus`, { method: 'POST' }),
};

// `{ check: true }` runs the import and saves nothing, answering the same
// report (docs/superpowers/specs/2026-11-27-import-check.md).
const importRoute = (route, { check = false } = {}) => `/import/${route}${check ? '?check=true' : ''}`;

export const importData = {
  preview: (file) => uploadCSV('/import/preview', file),
  customers: (file, opts) => uploadCSV(importRoute('customers', opts), file),
  suppliers: (file, opts) => uploadCSV(importRoute('suppliers', opts), file),
  inventory: (file, opts) => uploadCSV(importRoute('inventory', opts), file),
  jobs: (file, opts) => uploadCSV(importRoute('jobs', opts), file),
  cardFiles: (file, opts) => uploadCSV(importRoute('card-files', opts), file),
  templateUrl: (entity) => `${BASE}/import/template/${entity}`,
};

// ── Admin Settings ────────────────────────────────────────────────────────────

export const adminSettings = {
  get: (key) => request(`/admin/settings/${encodeURIComponent(key)}`),
  set: (key, value) => request(`/admin/settings/${encodeURIComponent(key)}`, {
    method: 'PUT',
    body: { value: typeof value === 'string' ? value : JSON.stringify(value) },
  }),
};

// ── Dispatch sessions (Jim2 'Dispatch #': recorded despatch batches) ─────────

// Customer credit notes and returns (docs/superpowers/specs/2026-11-09-returns-credit-notes.md).
// Managers and admins raise and apply; staff read and inspect; the returns list
// carries no money. Bodies go as the server names them.
export const creditNotes = {
  forJob: (jobId) => request(`/jobs/${encodeURIComponent(jobId)}/credit-notes`),
  // Lines of the invoice, or an amount inc GST — one or the other.
  raise: (jobId, { lines, amount, reason, creditDate }) => request(`/jobs/${encodeURIComponent(jobId)}/credit-notes`, {
    method: 'POST',
    body: {
      ...(lines ? { lines: lines.map((l) => ({ item_id: l.itemId, qty: l.qty, goods_back: !!l.goodsBack })) } : {}),
      ...(amount != null ? { amount } : {}),
      reason,
      ...(creditDate ? { credit_date: creditDate } : {}),
    },
  }),
  list: ({ customerId, withCredit } = {}) => {
    const q = new URLSearchParams();
    if (customerId) q.set('customer_id', customerId);
    if (withCredit) q.set('with_credit', 'true');
    const query = q.toString();
    return request(`/credit-notes${query ? `?${query}` : ''}`);
  },
  apply: (noteId, jobId, amount) => request(`/credit-notes/${encodeURIComponent(noteId)}/apply`, {
    method: 'POST', body: { job_id: jobId, amount },
  }),
  inspect: (noteId, lineId, outcome) => request(`/credit-notes/${encodeURIComponent(noteId)}/lines/${lineId}/inspect`, {
    method: 'POST', body: { outcome },
  }),
  returns: (status = 'waiting') => request(`/returns?status=${encodeURIComponent(status)}`),
  pdfUrl: (noteId) => `${BASE}/credit-notes/${encodeURIComponent(noteId)}/pdf`,
};

// How long a job may sit at each status, in working days; 0 is no limit
// (docs/superpowers/specs/2026-11-09-status-times.md). Anyone reads; admins set.
export const statusTimes = {
  get: () => request('/status-allowances'),
  save: (allowances) => request('/status-allowances', { method: 'PUT', body: { allowances } }),
};

// Crash reports (docs/superpowers/specs/2026-11-08-crash-reports.md): anyone
// signed in sends one; admins read them. A screenshot travels as a data URL.
export const crashReports = {
  send: (report) => request('/crash-reports', { method: 'POST', body: report }),
  addDetails: (id, details) => request(`/crash-reports/${id}/details`, { method: 'PATCH', body: details }),
  list: ({ status, kind } = {}) => {
    const q = new URLSearchParams();
    if (status) q.set('status', status);
    if (kind) q.set('kind', kind);
    const query = q.toString();
    return request(`/crash-reports${query ? `?${query}` : ''}`);
  },
  get: (id) => request(`/crash-reports/${id}`),
  review: (id, body) => request(`/crash-reports/${id}`, { method: 'PATCH', body }),
  remove: (id) => request(`/crash-reports/${id}`, { method: 'DELETE' }),
  screenshotUrl: (id) => `${BASE}/crash-reports/${id}/screenshot`,
};

// The production board (docs/superpowers/specs/2026-11-07-production-board.md):
// work in hand by lane, and handing a job's work at one lane to another lane
// and optionally a person. A hand-off never changes the job's status.
// board → { lanes: [{ key, label }], cards: [{ job_id, lane, customer_name,
// cust_ref, due, priority, order_category, status, holder, since, lines }],
// holders: [names used before] }
export const production = {
  board: () => request('/production-board'),
  handOff: ({ jobId, fromLane, toLane, holder }) =>
    request('/production-board/hand-off', {
      method: 'POST',
      body: { job_id: jobId, from_lane: fromLane, to_lane: toLane, holder: holder || null },
    }),
};

export const dispatchSessions = {
  // lines: [{ jobId, shipVia, shipRef, cartons, advanceStatus, again }]
  // `again`: a job that has gone already is sent as a further consignment (F22).
  // `despatchDate` (YYYY-MM-DD): the day the batch goes — after the carrier's
  // cut-off, the next collection (B1-07). Today, the browser's, unless given:
  // the API's own today is UTC's, yesterday in a Sydney morning.
  create: (lines, { despatchDate } = {}) =>
    request('/dispatch-sessions', {
      method: 'POST',
      body: {
        lines: lines.map(l => ({ job_id: l.id, ship_via: l.shipVia, ship_ref: l.shipRef, cartons: l.cartons, advance_status: l.advanceStatus, again: !!l.again })),
        despatch_date: despatchDate || localDay(),
      },
    }),
  list: () => request('/dispatch-sessions'),
  get: (id) => request(`/dispatch-sessions/${id}`),
};

// ── Saved nav-tree lists (server-synced; Jim2 25 per node, per user) ─────────

export const savedLists = {
  list: () => request('/saved-lists'),
  create: ({ id, name, node, filter = null }) =>
    request('/saved-lists', { method: 'POST', body: { id, name, node, filter } }),
  update: (id, patch) =>
    request(`/saved-lists/${encodeURIComponent(id)}`, { method: 'PATCH', body: patch }),
  delete: (id) =>
    request(`/saved-lists/${encodeURIComponent(id)}`, { method: 'DELETE' }),
};

// ── Health ───────────────────────────────────────────────────────────────────

export const health = {
  check: () => request('/health'),
};
