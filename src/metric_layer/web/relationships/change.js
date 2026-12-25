// The page's four changes, each in a dialog (contract Part 11, D15.1; board
// P11-RelationshipStates):
//
//   linkDialog         Link two tables: a column, the key it points to, the data check, the
//                      entity's name, what becomes possible, the YAML diff
//   dimensionsDialog   Add a table (its key, its semantic model's name, its dimensions) and
//                      Expose dimensions (tick columns of a table that is already added)
//   removeDialog       Remove a link, with the warning that names what uses it
//
// Each sends names only. flow.js makes the diff and saves or proposes.

import { el } from "../dom.js";
import { plural } from "../format.js";
import { field, openDialog, select, textInput } from "./dialog.js";
import { changeFlow } from "./flow.js";
import { columnName, dimensionOf, entityOf, sameName, kindText, labelFor, labelProblem, modelNameFor, mono, nameProblem, notice, plainColumn, sentence, someOf, typeText } from "./words.js";

const CHOOSE = { value: "", label: "Choose a column", disabled: true };

// "After the next build, Gross adds and Spend can be grouped by group__owner and 1 more."
// Predicted from the map; the build makes it true (D15.5).
function possible(data, semanticModels, dimensions) {
  if (!dimensions.length) return null;
  const metrics = [...new Set(data.models.filter((model) => semanticModels.includes(model.semanticModel)).flatMap((model) => model.metrics))]
    .map((name) => data.labels.get(name) || name);
  return notice("info", "After the next build, ",
    metrics.length ? el("b", {}, someOf(metrics)) : ["metrics on ", mono(someOf(semanticModels))],
    " can be grouped by ", mono(dimensions[0]), dimensions.length > 1 ? ` and ${dimensions.length - 1} more` : "", ".");
}

// The columns that become dimensions: a tick box and a label for each.
//   rows: [{column: {name, type}, has, ticked, label, fixed, tag}]
//     has      the column is a dimension already (its label can't be changed here)
//     ticked   how the box starts: `has` unless said
//     fixed    the box can't be changed (`tag` says why)
//   -> {node, picked() -> [{column, label}] newly ticked, unticked() -> [names] no longer
//       ticked, bad() -> true when a label is refused}
function dimensionRows(title, rows, onChange) {
  const made = rows.map((row) => {
    const tick = el("input", { type: "checkbox", class: "check" });
    tick.checked = Boolean(row.ticked ?? row.has);
    const input = textInput(row.label ?? labelFor(row.column.name), { "aria-label": `Label for ${row.column.name}`, maxlength: "200" });
    const tag = el("span", { class: "rel-tick-note" });
    const wrong = el("div", { class: "rel-hint bad", hidden: "" });
    const locked = Boolean(row.fixed || row.has);
    tick.disabled = Boolean(row.fixed);
    const state = { row, tick, input, problem: null, wrong };
    const sync = () => {
      input.disabled = !tick.checked || locked;
      tag.replaceChildren(tick.checked && !row.has && row.marksNew ? el("span", { class: "rel-new" }, "New") : "", ` · ${row.tag || typeText(row.column.type)}`);
      state.problem = tick.checked && !locked ? labelProblem(input.value.trim()) : null;
      wrong.textContent = state.problem || "";
      wrong.hidden = !state.problem;
      if (state.problem) input.setAttribute("aria-invalid", "true");
      else input.removeAttribute("aria-invalid");
    };
    tick.addEventListener("change", () => {
      sync();
      onChange();
    });
    input.addEventListener("input", () => {
      sync();
      onChange();
    });
    sync();
    state.node = el("div", { class: "rel-dim-row" },
      el("label", { class: "rel-tick" }, tick, el("span", { class: "rel-tick-text" }, mono(row.column.name), tag)),
      el("div", { class: "rel-dim-label" }, input, wrong));
    state.node.dataset.column = row.column.name;
    return state;
  });
  const node = el("div", { class: "rel-group", role: "group", "aria-label": title },
    el("div", { class: "rel-group-title" }, title),
    made.length
      ? [el("div", { class: "rel-dim-head", "aria-hidden": "true" }, el("span", {}, "Column"), el("span", {}, "Label")), ...made.map((each) => each.node)]
      : el("p", { class: "rel-hint" }, "No other columns."));
  return {
    node,
    picked: () => made.filter((each) => each.tick.checked && !each.row.has).map((each) => ({ column: each.row.column.name, label: each.input.value.trim() || labelFor(each.row.column.name) })),
    unticked: () => made.filter((each) => !each.tick.checked && each.row.has).map((each) => each.row.column.name),
    bad: () => made.some((each) => each.problem),
    // The server refused a dimension's name ("brand is already an entity of brands…"): said
    // at the row whose column or label it names, until that row changes. False when no row is named.
    refuse(message) {
      const named = String(message).split(" ")[0].toLowerCase();
      const at = made.find((each) => each.tick.checked && !each.row.has
        && (each.row.column.name.toLowerCase() === named || each.input.value.trim().toLowerCase().replace(/\s+/g, "_") === named));
      if (!at) return false;
      at.wrong.textContent = message;
      at.wrong.hidden = false;
      at.input.setAttribute("aria-invalid", "true");
      return true;
    },
  };
}

// The check's answer as a line: green when every row matches, amber when some don't, red
// when the key isn't unique or the types differ (those stop the link).
function checkLine(answer, names) {
  const refusedIt = !answer.toUnique || !answer.typeMatch;
  const warnings = (Array.isArray(answer.warnings) ? answer.warnings : []).filter((text) => !String(answer.summary || "").includes(text));
  const tone = refusedIt ? "bad" : warnings.length || answer.unmatched > 0 ? "warn" : "ok";
  return notice(tone,
    el("div", {}, sentence(answer.summary, names)),
    warnings.map((text) => el("div", {}, sentence(text, names))),
    !answer.toUnique ? el("div", {}, "Pick a column with one row per value.") : null,
    typeof answer.ms === "number" ? el("div", { class: "rel-notice-small" }, `Checked in ${Math.round(answer.ms).toLocaleString("en-US")} ms`) : null);
}

// "brand is already the key of dim_brands. Pick another name." and a button that uses the
// name the server suggests.
function nameRefusal(message, suggestion, use) {
  return [message, " ", el("button", { type: "button", class: "rel-text-button", onclick: use }, `Use ${suggestion}`)];
}

// Which field a refused name belongs to, from the server's sentence (D15.4): a semantic
// model's name, a dimension's, or (the rest, "Pick another name.") the entity's.
function refusedField(error) {
  if (error.code !== "bad_request") return null;
  if (/is already a semantic model/.test(error.message)) return "model";
  if (/Give (the dimension|this one) another name/.test(error.message)) return "dimension";
  return /Pick another name/.test(error.message) || (Array.isArray(error.suggestions) && error.suggestions.length) ? "entity" : null;
}

// A refused semantic model's name, at its field, with the server's suggestion when it has one.
function refuseModelName(made, error, again) {
  const suggestion = Array.isArray(error.suggestions) ? error.suggestions[0] : null;
  made.say(suggestion ? nameRefusal(error.message, suggestion, () => {
    made.control.value = suggestion;
    again();
  }) : error.message, true);
  return true;
}

// ---- Link two tables ----

// linkDialog(view, data, {from, to, entity, onSaved}): from and to are {model, column}, each
// part optional (a suggestion fills all of it; the page's button none).
export function linkDialog(view, data, { from = {}, to = {}, onSaved = null } = {}) {
  const dialog = openDialog(view, { title: "Link two tables", sub: "Pick a column and the column it points to. ml checks the data before anything is written." });
  const added = new Map(data.models.map((model) => [model.name, model]));
  const waiting = new Map(data.unmodelled.map((model) => [model.name, model]));
  const table = (name) => added.get(name) || waiting.get(name) || null;
  const taken = data.models.map((model) => model.semanticModel);

  const fromOptions = data.models.map((model) => ({ value: model.name, label: model.name }));
  const toOptions = [...fromOptions, ...data.unmodelled.map((model) => ({ value: model.name, label: `${model.name} · not in the semantic layer yet` }))];
  const columnsOf = (name, side) => [CHOOSE, ...((table(name) || {}).columns || []).map((column) => {
    // A column that is an entity already can't be made one again: a link is removed first.
    const entity = side === "from" && added.has(name) ? entityOf(added.get(name), column) : null;
    const odd = !plainColumn(column.name);
    return {
      value: column.name, disabled: Boolean(entity) || odd,
      label: `${column.name} · ${entity ? (entity.type === "foreign" ? `already links (${entity.name})` : `already the ${entity.type} entity`) : odd ? "not a plain column name" : typeText(column.type)}`,
    };
  })];

  // A name handed in (a suggestion's) is picked as the table spells it.
  const spelt = (name, column) => (((table(name) || {}).columns || []).find((each) => sameName(each.name, column)) || {}).name || "";
  const fromTable = select(fromOptions, added.has(from.model) ? from.model : (fromOptions[0] || {}).value);
  const fromColumn = select(columnsOf(fromTable.value, "from"), spelt(fromTable.value, from.column));
  const toTable = select(toOptions, table(to.model) ? to.model : (toOptions.find((option) => option.value !== fromTable.value) || toOptions[0] || {}).value);
  const toColumn = select(columnsOf(toTable.value, "to"), spelt(toTable.value, to.column));

  const checkSlot = el("div", { class: "rel-slot", "aria-live": "polite" });
  const addSlot = el("div", { class: "rel-slot" });
  const entityInput = textInput("", { maxlength: "200" });
  const entity = field("Entity name", entityInput);
  const kindBox = el("div", { class: "rel-readonly" }, "many to one");
  const kindNote = el("span", { class: "rel-hint" });
  const names = el("div", { class: "rel-pair", hidden: "" }, entity.node,
    el("div", { class: "rel-field" }, el("span", { class: "rel-field-label" }, "Kind"), kindBox, kindNote));
  const possibleSlot = el("div", { class: "rel-slot" });
  const slot = el("div", { class: "rel-slot rel-preview" });

  let checked = null; // the check's answer for the four names picked now
  let asked = 0;
  let timer = null;
  let typed = false; // the entity's name was typed, so the check's suggestion doesn't replace it
  let fixedEntity = null; // the target column's own entity: the link uses that name
  let modelName = null; // the fields for a target that isn't in the semantic layer yet
  let dimensions = null;
  let serverSaid = false; // the server refused the entity's name: its sentence stays under the field

  const picked = () => (fromTable.value && fromColumn.value && toTable.value && toColumn.value
    ? { from: { model: fromTable.value, column: fromColumn.value }, to: { model: toTable.value, column: toColumn.value } } : null);
  const adding = () => (waiting.has(toTable.value) && modelName
    ? { name: modelName.control.value.trim(), dimensions: dimensions ? dimensions.picked() : [] } : null);
  const wrong = () => {
    const entityWrong = fixedEntity ? null : nameProblem(entityInput.value.trim());
    if (!serverSaid) entity.say(entityWrong || null, Boolean(entityWrong));
    let modelWrong = null;
    if (waiting.has(toTable.value) && modelName) {
      const name = modelName.control.value.trim();
      modelWrong = nameProblem(name) || (taken.includes(name) ? `${name} is already a semantic model, on ${data.models.find((model) => model.semanticModel === name).name}.` : null);
      modelName.say(modelWrong, Boolean(modelWrong));
    }
    return Boolean(entityWrong || modelWrong || (dimensions && dimensions.bad()));
  };

  const flow = changeFlow(view, dialog, {
    slot, onSaved,
    blocked: () => !checked || !checked.toUnique || !checked.typeMatch,
    change() {
      const pair = picked();
      if (!pair || !checked || !checked.toUnique || !checked.typeMatch || wrong() || checked.entityProblem) return null;
      const change = { kind: "link", ...pair, entity: entityInput.value.trim() };
      if (adding()) change.addSemanticModel = adding();
      return change;
    },
    // Preview and Save refuse a taken name as the check does (the name was free a moment ago).
    refused(error) {
      const where = refusedField(error);
      if (where === "model" && modelName) return refuseModelName(modelName, error, () => refresh());
      if (where === "dimension") return Boolean(dimensions && dimensions.refuse(error.message));
      if (where !== "entity") return false;
      if (refusedName(error.message, error.suggestions)) return true;
      serverSaid = true;
      entity.say(error.message, true);
      return true;
    },
  });

  // A name another table already uses as its key: said under the field, with the server's
  // suggestion one click away.
  function refusedName(message, suggestions) {
    const suggestion = Array.isArray(suggestions) ? suggestions[0] : null;
    if (!suggestion) return false;
    serverSaid = true;
    entity.say(nameRefusal(message, suggestion, () => {
      entityInput.value = suggestion;
      typed = true;
      refresh();
    }), true);
    return true;
  }

  function drawAdding() {
    const target = waiting.get(toTable.value);
    if (!target) {
      modelName = null;
      dimensions = null;
      addSlot.replaceChildren();
      return;
    }
    modelName = field("Semantic model name", textInput(modelNameFor(target.name, taken), { maxlength: "200" }),
      { hint: `${target.name} isn't in the semantic layer yet, so ml adds it.` });
    modelName.control.addEventListener("input", () => refresh());
    dimensions = dimensionRows("Columns that become dimensions",
      target.columns.filter((column) => column.name !== toColumn.value).map((column) => (plainColumn(column.name)
        ? { column, ticked: true } // a new table's columns start ticked: they are what the link is for
        : { column, fixed: true, tag: "not a plain column name" })),
      () => refresh());
    addSlot.replaceChildren(modelName.node, dimensions.node);
  }

  function drawChecked() {
    const pair = picked();
    const target = added.get(pair.to.model);
    const ownColumn = target ? target.columns.find((each) => sameName(each.name, pair.to.column)) : null;
    const own = ownColumn ? entityOf(target, ownColumn) : null;
    fixedEntity = own ? own.name : null;
    if (fixedEntity || !typed) entityInput.value = fixedEntity || checked.entity || "";
    entityInput.readOnly = Boolean(fixedEntity);
    serverSaid = false;
    entity.hint(fixedEntity ? `It is already the ${own.type} entity on ${pair.to.model}, so the link uses that name.` : "Suggested by ml. You can rename it.");
    const types = Array.isArray(checked.types) ? checked.types : ["foreign", "primary"];
    kindBox.textContent = kindText(types[1] === "unique" && types[0] === "unique" ? "one_to_one" : "many_to_one");
    kindNote.textContent = `Picked by ml: ${types[0]} on ${pair.from.model}, ${types[1]} on ${pair.to.model}.`;
    const fine = checked.toUnique && checked.typeMatch;
    names.hidden = !fine;
    checkSlot.replaceChildren(checkLine(checked, [columnName(pair.from), columnName(pair.to), pair.from.model, pair.to.model]));
    const reached = Object.entries(checked.newDimensions || {}).filter(([, list]) => Array.isArray(list) && list.length);
    possibleSlot.replaceChildren(...[fine ? possible(data, reached.map(([name]) => name), [...new Set(reached.flatMap(([, list]) => list))]) : null].filter(Boolean));
  }

  // Runs the check, then makes the diff. `loud` is for new columns: the old answer goes and
  // the line says it is checking. A changed name or tick asks again quietly, for what
  // becomes possible.
  async function check(loud) {
    const pair = picked();
    const call = ++asked;
    if (!pair) {
      checked = null;
      names.hidden = true;
      checkSlot.replaceChildren();
      possibleSlot.replaceChildren();
      flow.update({ now: true });
      return;
    }
    if (loud) {
      checked = null;
      names.hidden = true;
      possibleSlot.replaceChildren();
      checkSlot.replaceChildren(notice("info", "Checking ", mono(columnName(pair.from)), " against ", mono(columnName(pair.to)), "…"));
      flow.update({ now: true });
    }
    const body = { ...pair };
    if (!loud && entityInput.value.trim() && !nameProblem(entityInput.value.trim())) body.entity = entityInput.value.trim();
    if (adding() && !nameProblem(adding().name)) body.addSemanticModel = adding();
    let answer;
    try {
      answer = await view.api.post("/relationships/check", body);
    } catch (error) {
      if (error.code === "aborted" || call !== asked || !dialog.open) return;
      if (loud) checkSlot.replaceChildren(notice("bad", error.message));
      else flow.update({ now: true });
      return;
    }
    if (call !== asked || !dialog.open) return;
    checked = answer;
    drawChecked();
    wrong();
    // The check says when the name is another table's key; there is no diff to make until it isn't.
    if (answer.entityProblem && !refusedName(answer.entityProblem, answer.suggestions)) {
      serverSaid = true;
      entity.say(answer.entityProblem, true);
    }
    flow.update({ now: true });
  }

  function refresh({ loud = false } = {}) {
    clearTimeout(timer);
    if (loud) {
      check(true);
      return;
    }
    serverSaid = false;
    wrong();
    flow.hold(); // Save goes off until the new diff is in
    timer = setTimeout(() => check(false), 250);
  }

  const fill = (control, options, value = "") => {
    control.replaceChildren(...select(options, value).children);
    control.value = options.some((option) => option.value === value && !option.disabled) ? value : "";
  };
  fromTable.addEventListener("change", () => {
    fill(fromColumn, columnsOf(fromTable.value, "from"));
    typed = false;
    refresh({ loud: true });
  });
  toTable.addEventListener("change", () => {
    fill(toColumn, columnsOf(toTable.value, "to"));
    typed = false;
    drawAdding();
    refresh({ loud: true });
  });
  fromColumn.addEventListener("change", () => {
    typed = false;
    refresh({ loud: true });
  });
  toColumn.addEventListener("change", () => {
    typed = false;
    drawAdding();
    refresh({ loud: true });
  });
  entityInput.addEventListener("input", () => {
    typed = true;
    refresh();
  });
  dialog.body.replaceChildren(
    el("div", { class: "rel-group", role: "group", "aria-label": "From: the column that points" },
      el("div", { class: "rel-group-title" }, "From: the column that points"),
      el("div", { class: "rel-pair" }, field("Table", fromTable).node, field("Column", fromColumn).node)),
    el("div", { class: "rel-group", role: "group", "aria-label": "Points to: the key it names" },
      el("div", { class: "rel-group-title" }, "Points to: the key it names"),
      el("div", { class: "rel-pair" }, field("Table", toTable).node, field("Column", toColumn).node)),
    checkSlot, names, addSlot, possibleSlot, slot);
  view.signal.addEventListener("abort", () => clearTimeout(timer), { once: true });
  drawAdding();
  if (picked()) check(true);
  return dialog;
}

// ---- Add a table, and Expose dimensions ----

const KEY_ENDINGS = ["_id", "_key", "_code", "_name"];

// dimensionsDialog(view, data, {model, onSaved}): Expose dimensions when `model` is in the
// semantic layer; Add a table when it isn't (or when no model is named).
export function dimensionsDialog(view, data, { model = null, onSaved = null } = {}) {
  const known = data.models.find((each) => each.name === model) || null;
  return known ? exposeDialog(view, data, known, onSaved) : addDialog(view, data, model, onSaved);
}

function exposeDialog(view, data, model, onSaved) {
  const dialog = openDialog(view, { title: "Expose dimensions", sub: [`${model.semanticModel} · `, mono(model.name)] });
  const slot = el("div", { class: "rel-slot rel-preview" });
  const possibleSlot = el("div", { class: "rel-slot" });
  const hint = el("p", { class: "rel-hint" }, "Tick a column to expose it, or untick one to take it away. A dimension's label is changed in its YAML file.");
  let flow = null;
  const rows = dimensionRows(`Columns of ${model.name}`, model.columns.map((column) => {
    const has = dimensionOf(model, column) || (column.dimension ? { label: null, type: null } : null);
    const isKey = (entityOf(model, column) || {}).type === "primary";
    if (has && has.type === "time") return { column, has: true, label: has.label, fixed: true, tag: "time dimension" };
    if (has) return { column, has: true, label: has.label, tag: isKey ? "the key" : null };
    if (!plainColumn(column.name)) return { column, fixed: true, tag: "not a plain column name" };
    return { column, marksNew: true, tag: isKey ? "the key" : null };
  }), () => flow.update());

  // Who can group by a dimension of this table: its own metrics, and those of every table
  // that links to it.
  const reach = [model.semanticModel, ...data.links.filter((link) => link.to.model === model.name)
    .map((link) => (data.models.find((each) => each.name === link.from.model) || {}).semanticModel)].filter(Boolean);
  flow = changeFlow(view, dialog, {
    slot, onSaved,
    refused: (error) => refusedField(error) === "dimension" && rows.refuse(error.message),
    change() {
      const add = rows.picked();
      const remove = rows.unticked();
      possibleSlot.replaceChildren(...[possible(data, [...new Set(reach)],
        model.primaryEntity ? add.map((each) => `${model.primaryEntity}__${each.column}`) : [])].filter(Boolean));
      hint.hidden = Boolean(add.length || remove.length);
      if ((!add.length && !remove.length) || rows.bad()) return null;
      return { kind: "dimensions", model: model.name, add, remove };
    },
  });
  dialog.body.replaceChildren(rows.node, hint, possibleSlot, slot);
  return dialog;
}

function addDialog(view, data, start, onSaved) {
  const dialog = openDialog(view, { title: "Add a table" });
  const waiting = new Map(data.unmodelled.map((model) => [model.name, model]));
  const taken = data.models.map((model) => model.semanticModel);
  const tableSelect = select(data.unmodelled.map((model) => ({ value: model.name, label: model.name })), waiting.has(start) ? start : null);
  const keySelect = select([CHOOSE]);
  const keySlot = el("div", { class: "rel-slot", "aria-live": "polite" });
  const entity = field("Entity name", textInput("", { maxlength: "200" }), { hint: "The name links to this table use." });
  const modelName = field("Semantic model name", textInput("", { maxlength: "200" }));
  const rowsSlot = el("div", { class: "rel-slot" });
  const slot = el("div", { class: "rel-slot rel-preview" });
  let rows = null;
  let keyCheck = null; // the check's answer for the key picked now: {toUnique, toValues, toRows, toNulls, entityProblem, ...}
  let asked = 0;
  let timer = null;
  let typed = false;

  const target = () => waiting.get(tableSelect.value) || null;
  const wrong = () => {
    const entityName = entity.control.value.trim();
    const entityWrong = nameProblem(entityName);
    // A name another table's key uses is the check's to say (keyCheck.entityProblem), with its suggestion.
    const taking = !entityWrong && keyCheck && keyCheck.entityProblem ? keyCheck : null;
    const suggestion = taking && Array.isArray(taking.suggestions) ? taking.suggestions[0] : null;
    entity.say(entityWrong || (taking ? (suggestion ? nameRefusal(taking.entityProblem, suggestion, () => {
      entity.control.value = suggestion;
      typed = true;
      checkKey(true);
    }) : taking.entityProblem) : null), Boolean(entityWrong || taking));
    const name = modelName.control.value.trim();
    const modelWrong = nameProblem(name) || (taken.includes(name) ? `${name} is already a semantic model, on ${data.models.find((model) => model.semanticModel === name).name}.` : null);
    modelName.say(modelWrong, Boolean(modelWrong));
    return Boolean(entityWrong || taking || modelWrong || (rows && rows.bad()));
  };
  const flow = changeFlow(view, dialog, {
    slot, onSaved: (saved) => onSaved?.({ ...saved, added: tableSelect.value }),
    blocked: () => !keyCheck || !keyCheck.toUnique,
    refused(error) {
      const where = refusedField(error);
      if (where === "model") return refuseModelName(modelName, error, () => flow.update({ now: true }));
      if (where === "dimension") return Boolean(rows && rows.refuse(error.message));
      if (where !== "entity") return false;
      const suggestion = Array.isArray(error.suggestions) ? error.suggestions[0] : null;
      entity.say(suggestion ? nameRefusal(error.message, suggestion, () => {
        entity.control.value = suggestion;
        typed = true;
        checkKey(true);
      }) : error.message, true);
      return true;
    },
    change() {
      if (!target() || !keySelect.value || !keyCheck || !keyCheck.toUnique || wrong()) return null;
      return {
        kind: "dimensions", model: target().name, add: rows ? rows.picked() : [], remove: [],
        addSemanticModel: { name: modelName.control.value.trim(), entity: entity.control.value.trim(), key: keySelect.value },
      };
    },
  });

  function drawRows() {
    rows = dimensionRows("Columns that become dimensions",
      target().columns.filter((column) => column.name !== keySelect.value).map((column) => (plainColumn(column.name)
        ? { column, ticked: true } : { column, fixed: true, tag: "not a plain column name" })),
      () => {
        wrong();
        flow.update();
      });
    rowsSlot.replaceChildren(rows.node);
  }

  // Is the key unique, and is the entity's name free? One query (POST /relationships/check
  // with the key alone). `quiet` is for a name that was typed: the line about the key stays.
  async function checkKey(quiet = false) {
    clearTimeout(timer);
    const table = target();
    const key = keySelect.value;
    const call = ++asked;
    if (!quiet) keyCheck = null;
    if (!key) {
      keySlot.replaceChildren();
      flow.update({ now: true });
      return;
    }
    const full = columnName({ model: table.name, column: key });
    if (!quiet) {
      keySlot.replaceChildren(notice("info", "Checking ", mono(full), "…"));
      flow.update({ now: true });
    }
    const body = { to: { model: table.name, column: key } };
    const name = entity.control.value.trim();
    if (quiet && name && !nameProblem(name)) body.entity = name;
    let answer;
    try {
      answer = await view.api.post("/relationships/check", body);
    } catch (error) {
      if (error.code === "aborted" || call !== asked || !dialog.open) return;
      keySlot.replaceChildren(notice("bad", error.message));
      return;
    }
    if (call !== asked || !dialog.open) return;
    keyCheck = answer;
    const values = plural(Number(answer.toValues) || 0, "value");
    keySlot.replaceChildren(answer.toUnique
      ? notice(answer.toNulls > 0 ? "warn" : "ok", el("div", {}, mono(full), ` is unique (${values}).`),
        answer.toNulls > 0 ? el("div", {}, `${plural(answer.toNulls, "row")} ${answer.toNulls === 1 ? "has" : "have"} no value in it.`) : null)
      : notice("bad", (Array.isArray(answer.warnings) && answer.warnings.length ? answer.warnings : [answer.summary]).map((text) => el("div", {}, sentence(text, [full, table.name]))),
        el("div", {}, "Pick a column with one row per value.")));
    if (!quiet && !typed && answer.entity) entity.control.value = answer.entity;
    wrong();
    flow.update({ now: true });
  }

  function pickKey() {
    typed = false;
    entity.control.value = ""; // the check suggests a free name
    drawRows();
    checkKey();
  }

  function pickTable() {
    const table = target();
    if (!table) return;
    dialog.sub([mono(table.name), ` · ${typeof table.rowsAbout === "number" ? `about ${plural(table.rowsAbout, "row")}` : table.resourceType || "model"} · no semantic model yet`]);
    const plain = table.columns.filter((column) => plainColumn(column.name));
    const guess = KEY_ENDINGS.map((ending) => plain.find((column) => column.name.toLowerCase().endsWith(ending))).find(Boolean)
      || plain.find((column) => /^(id|key|code)$/i.test(column.name)) || null;
    keySelect.replaceChildren(...select([CHOOSE, ...table.columns.map((column) => ({
      value: column.name, disabled: !plainColumn(column.name),
      label: `${column.name} · ${plainColumn(column.name) ? typeText(column.type) : "not a plain column name"}`,
    }))]).children);
    keySelect.value = guess ? guess.name : "";
    modelName.control.value = modelNameFor(table.name, taken);
    pickKey();
  }

  tableSelect.addEventListener("change", pickTable);
  keySelect.addEventListener("change", pickKey);
  entity.control.addEventListener("input", () => {
    typed = true;
    if (keyCheck) keyCheck = { ...keyCheck, entityProblem: null }; // the old answer was about another name
    wrong();
    flow.hold();
    clearTimeout(timer);
    timer = setTimeout(() => checkKey(true), 250);
  });
  view.signal.addEventListener("abort", () => clearTimeout(timer), { once: true });
  modelName.control.addEventListener("input", () => {
    wrong();
    flow.update();
  });

  if (!data.unmodelled.length) {
    dialog.body.replaceChildren(notice("quiet", "Every table is in the semantic layer already."));
    dialog.foot.replaceChildren(el("button", { type: "button", class: "primary", onclick: () => dialog.close() }, "Done"));
    return dialog;
  }
  dialog.body.replaceChildren(
    el("div", { class: "rel-pair" }, field("Table", tableSelect).node, field("Its key (the primary entity)", keySelect).node),
    keySlot,
    el("div", { class: "rel-pair" }, entity.node, modelName.node),
    rowsSlot, slot);
  pickTable();
  return dialog;
}

// ---- Remove a link ----

export function removeDialog(view, data, link, { onSaved = null } = {}) {
  const dialog = openDialog(view, {
    title: "Remove this link?",
    sub: [mono(columnName(link.from)), " → ", mono(columnName(link.to)), ` · ${link.entity}`],
  });
  const slot = el("div", { class: "rel-slot rel-preview" });
  dialog.body.replaceChildren(slot);
  changeFlow(view, dialog, {
    slot, onSaved, verb: "Remove link", danger: true,
    change: () => ({ kind: "unlink", from: { model: link.from.model, column: link.from.column } }),
  }).update({ now: true });
  return dialog;
}
