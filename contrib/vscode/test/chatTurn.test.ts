// Test what the Chat view shows of a turn beside its answer, and the
// commands of its text box.

import { strict as assert } from "node:assert";
import { test } from "node:test";
import * as vm from "node:vm";

import { pageScript } from "./page_script";

import {
  adopted,
  chipsHtml,
  commandAdvice,
  commandOf,
  copyOf,
  COMMANDS_AFTER,
  filterArgs,
  filtersLine,
  lacksCommands,
  linkCitations,
  MAX_QUOTE,
  openCitedLabel,
  page,
  parseMeta,
  parseReply,
  parseSaid,
  quoteSelection,
  sideWord,
  slashCommands,
  slashMatches,
  sourcesOf,
  stepsLine,
  type Turn,
  turnsHtml,
  withoutValue,
  withPlainCredits,
} from "../src/chat";
import { slashHtml } from "../src/html";

/** A reply as the chat tool of an ish with commands writes one. */
const TEXT = JSON.stringify({
  chat: "4e77995ede6e",
  searched: ["how is the lexical half used"],
  text: "It runs when the query names something [1].",
  cited: [
    {
      n: 1,
      path: "application/ranking.py",
      type: "code",
      location: { kind: "lines", start: 41, end: 48 },
      symbol: "is_code_like",
      url: "file:///workspace/ish/application/ranking.py#L41-48",
    },
  ],
});

/** The `_meta` of that reply. */
const META = {
  chat: "4e77995ede6e",
  standing: "new",
  footer: { seconds: 8.4, model: "sonnet", read: 3, cost_usd: 0.04, line: "8.4 s · sonnet · read 3 chunks · $0.040" },
  steps: [
    { stage: "searching", text: "Searching", done: "searched" },
    { stage: "reading", text: "Reading 3 chunks", done: "read 3 chunks" },
    { stage: "writing", text: "sonnet writing the answer, turn 1 of 2", done: "wrote the answer" },
    { stage: "writing", text: "sonnet writing the answer, turn 2 of 2", done: "wrote the answer" },
    { stage: "odd" },
  ],
  sources: [
    {
      n: 1,
      cited: true,
      path: "application/ranking.py",
      type: "code",
      location: { kind: "lines", start: 41, end: 48 },
      symbol: "is_code_like",
      url: "file:///workspace/ish/application/ranking.py#L41-48",
      text: 'def is_code_like(query: str) -> bool:\n    """Return <True>."""',
    },
    {
      cited: false,
      path: ".claude/CLAUDE.md",
      type: "doc",
      location: { kind: "lines", start: 696, end: 710 },
      symbol: "The is_code_like gate",
      url: "file:///workspace/ish/.claude/CLAUDE.md#L696-710",
    },
    { cited: true, path: "x.py" },
    "not a source",
  ],
  filters: { type: ["code"], label: [], under: "", words: "type:code" },
  model: "sonnet",
};

test("a reply with _meta gives the steps, the footer, and every source", () => {
  const reply = parseReply(TEXT, META);
  const meta = reply.meta;
  assert.ok(meta !== undefined);
  assert.equal(meta.standing, "new");
  assert.equal(meta.footer, "8.4 s · sonnet · read 3 chunks · $0.040");
  assert.deepEqual(meta.steps, ["searched", "read 3 chunks", "wrote the answer", "wrote the answer"]);
  assert.deepEqual(meta.filters, { types: ["code"], labels: [], under: "" });
  assert.equal(meta.model, "sonnet");
  assert.equal(meta.models, undefined);
  // The cited source first, with its card text, then the one it read.
  const [cited, read, numberless] = meta.sources;
  assert.equal(meta.sources.length, 3);
  assert.deepEqual(
    [cited.n, cited.cited, cited.line, cited.end, cited.symbol],
    [1, true, 41, 48, "is_code_like"],
  );
  assert.ok(cited.text?.startsWith("def is_code_like"));
  assert.deepEqual([read.n, read.cited, read.text], [0, false, undefined]);
  // A source with no number is never a cited one.
  assert.equal(numberless.cited, false);
});

test("a reply of an older server has no _meta, and reads as before", () => {
  const reply = parseReply(TEXT);
  assert.equal(reply.meta, undefined);
  assert.equal(parseMeta(undefined), undefined);
  assert.equal(parseMeta("text"), undefined);
  assert.deepEqual(parseMeta({}), { steps: [], sources: [] });
});

test("a command that steers replies with its line, the filters, and the models", () => {
  const said = parseSaid(
    JSON.stringify({ chat: "c1", said: "Model: haiku. Choices: sonnet, haiku.", model: "haiku" }),
    { chat: "c1", filters: { type: [], label: ["spec"], under: "fw/" }, model: "haiku", models: ["sonnet", "haiku"] },
  );
  assert.deepEqual(said, {
    chat: "c1",
    said: "Model: haiku. Choices: sonnet, haiku.",
    filters: { types: [], labels: ["spec"], under: "fw/" },
    model: "haiku",
    models: ["sonnet", "haiku"],
  });
  const edit = parseSaid(JSON.stringify({ chat: "c1", question: "why?", server: { host: "docs.example.com" } }));
  assert.deepEqual(edit, { chat: "c1", question: "why?", host: "docs.example.com" });
  assert.throws(() => parseSaid("broken"), /not JSON/);
  // A command with no chat keeps none, so its reply names none.
  assert.deepEqual(parseSaid('{"said": "Filters: type:doc"}'), { said: "Filters: type:doc" });
  assert.deepEqual(parseSaid('{"said": "x", "note": "No index."}'), { said: "x", note: "No index." });
  assert.deepEqual(parseSaid('{"said": "x", "note": 3}'), { said: "x" });
  assert.throws(() => parseSaid("null"), /no object/);
});

test("a turn with _meta shows its steps, its actions, its footer, and its sources", () => {
  const reply = parseReply(TEXT, META);
  const turn: Turn = {
    question: "How does ish decide?",
    html: "<p>It runs when the query names something [1].</p>",
    cited: reply.cited,
    searched: reply.searched,
    steps: reply.meta?.steps,
    footer: reply.meta?.footer,
    sources: reply.meta?.sources,
  };
  const html = turnsHtml([turn]);
  assert.ok(html.includes("<span>searched · read 3 chunks · wrote the answer</span>"));
  assert.ok(html.includes('<button class="action" data-action="openCited" data-turn="0">Open the cited</button>'));
  assert.ok(html.includes('<button class="action" data-action="copy" data-turn="0">Copy</button>'));
  assert.ok(html.includes('<button class="action" data-action="retry">/retry</button>'));
  assert.ok(html.includes('<span class="footer">8.4 s · sonnet · read 3 chunks · $0.040</span>'));
  assert.ok(html.includes("Sources · 1 cited · 2 read"));
  assert.ok(html.includes("<summary>2 read, not cited</summary>"));
  assert.ok(html.includes('<a class="row read" href="#" data-turn="0" data-source="1">'));
  // The answer is busy, so no /retry, and only the last turn has one.
  assert.ok(!turnsHtml([turn], true).includes('data-action="retry"'));
  assert.equal(turnsHtml([turn, turn]).match(/data-action="retry"/g)?.length, 1);
});

test("the card of a citation holds its name, its place, Open, and its text", () => {
  const reply = parseReply(TEXT, META);
  const turn: Turn = {
    question: "q",
    html: "<p>a [1]</p>",
    cited: reply.cited,
    searched: [],
    sources: reply.meta?.sources,
  };
  const html = turnsHtml([turn]);
  assert.ok(
    html.includes(
      '<div class="card-source" id="card-0-1" hidden><div class="card-head"><span class="chip on">1</span>' +
        '<span class="card-name">is_code_like</span><span class="dim">ranking.py:41</span>' +
        '<span class="spacer"></span><a class="open" href="#" data-turn="0" data-cite="1">Open</a></div>',
    ),
  );
  // The text of a source is text, never markup.
  assert.ok(html.includes("&quot;&quot;&quot;Return &lt;True&gt;.&quot;&quot;&quot;</pre>"));
  // A source the answer read and did not cite has no card.
  assert.ok(!html.includes('id="card-0-0"'));
  // A cited source with no text, as an older server sends it, has a card with no text.
  const bare = turnsHtml([{ ...turn, sources: undefined }]);
  assert.ok(bare.includes('id="card-0-1"'));
  assert.ok(!bare.includes("card-text"));
});

test("an answer can hold no attribute the page acts on, only the chips it made", () => {
  // A model writes the answer. A link of its own with data-action="retry"
  // asked the server again when a person clicked it.
  const evil =
    '<p><a href="#" data-action="retry">click</a> <span data-cite="2" DATA-source=\'0\' ' +
    "data-turn=1>x</span> [1]</p>";
  const html = turnsHtml([
    { question: "q", html: evil, cited: parseReply(TEXT).cited, searched: [] },
  ]);
  const answer = html.slice(html.indexOf('<div class="answer"'), html.indexOf("</div>", html.indexOf('<div class="answer"')));
  assert.ok(!/data-action|data-source|data-turn="1"|data-cite="2"/i.test(answer), answer);
  assert.ok(answer.includes('<a class="chip" href="#" data-cite="1" aria-label="Source 1">1</a>'));
  assert.ok(answer.includes('<a href="#">click</a>'));
  // The page acts in an answer on a chip of linkCitations alone.
  assert.ok(page("n").includes('if (target.matches("a.chip[data-cite]"))'));
});

test("a `>` in a quoted value hides no attribute from the strip", () => {
  // The tags were split at the first `>`, so a `>` in a title ended the
  // tag early, and the data-action after it stayed and posted a retry.
  const trick = '<p><a class="chip" title=">" data-cite="1" data-action="retry">x</a> [1]</p>';
  const linked = linkCitations(trick, 1);
  assert.ok(linked.startsWith('<p><a class="chip" title=">">x</a> '), linked);
  assert.ok(!/data-action/.test(linked));
  // A data- word in the value of another attribute stays text of that value.
  assert.equal(
    linkCitations('<abbr title="a data-x=1 b">x</abbr>', 0),
    '<abbr title="a data-x=1 b">x</abbr>',
  );
  // In an answer, the page posts the source of a chip and nothing else.
  const html = page("n");
  assert.ok(html.includes('if (target.matches("a.chip[data-cite]"))'));
  assert.ok(html.includes('type: "open", turn: Number(answer.dataset.turn || 0), n: Number(target.dataset.cite)'));
});

test("the sources of a turn are the cited ones of an older server", () => {
  const reply = parseReply(TEXT);
  const turn = { cited: reply.cited, sources: undefined };
  assert.deepEqual(sourcesOf(turn).map((source) => [source.n, source.cited]), [[1, true]]);
  assert.equal(openCitedLabel(3), "Open the 3 cited");
});

test("a stopped turn says so, and offers /retry", () => {
  const html = turnsHtml([{ question: "why?", cited: [], searched: [], stopped: true, error: "Stopped." }]);
  assert.ok(html.includes('<div class="error stopped">Stopped.</div>'));
  assert.ok(html.includes('data-action="retry"'));
});

test("the steps of an answer show each step once, in order", () => {
  assert.equal(stepsLine(["searched", "read 3 chunks", "wrote the answer", "wrote the answer"]),
    "searched · read 3 chunks · wrote the answer");
  assert.equal(stepsLine([]), "");
});

test("the text box completes a command, with the models /model named", () => {
  const commands = slashCommands(["sonnet", "haiku"]);
  assert.deepEqual(
    commands.map((entry) => entry.cmd),
    ["/retry", "/edit", "/model", "/type", "/label", "/under", "/more", "/new"],
  );
  assert.equal(
    commands.find((entry) => entry.cmd === "/model")?.what,
    "Answer with another model: sonnet, haiku",
  );
  assert.equal(slashCommands().find((entry) => entry.cmd === "/model")?.what, "Answer with another model");
  assert.deepEqual(slashMatches("/mo", commands).map((entry) => entry.cmd), ["/model", "/more"]);
  assert.deepEqual(slashMatches("/", commands).length, 8);
  assert.deepEqual(slashMatches("/M", commands).map((entry) => entry.cmd), ["/model", "/more"]);
  // A question, and a command with its value, complete nothing.
  assert.deepEqual(slashMatches("why /mo", commands), []);
  assert.deepEqual(slashMatches("/model haiku", commands), []);
  const html = slashHtml(slashMatches("/mo", commands), 0);
  assert.ok(html.startsWith('<div class="slash-row selected" role="option" data-cmd="/model">'));
  assert.ok(html.includes('<div class="slash-row" role="option" data-cmd="/more">'));
});

test("the text box completes the commands of the server that the view runs, in its words", () => {
  const listed = [
    { name: "/new", argument: "", description: "forget the chat so far" },
    { name: "/export", argument: "[md|json] [PATH]", description: "write the chat" },
    { name: "/model", argument: "NAME", description: "answer with model NAME" },
  ];
  const commands = slashCommands(["sonnet"], listed);
  assert.deepEqual(commands, [
    { cmd: "/new", what: "forget the chat so far" },
    { cmd: "/model", what: "answer with model NAME: sonnet", argument: "NAME" },
  ]);
  assert.deepEqual(slashCommands([], []), []);
  // A row names what the command takes, and a pick takes the name alone.
  const html = slashHtml(commands, 1);
  assert.ok(html.includes('data-cmd="/model"><span class="slash-cmd">/model NAME</span>'));
  assert.ok(html.includes('data-cmd="/new"><span class="slash-cmd">/new</span>'));
});

test("a command line is its first word and the rest", () => {
  assert.deepEqual(commandOf("  /type code  doc "), ["/type", "code  doc"]);
  assert.deepEqual(commandOf("/retry"), ["/retry", ""]);
});

test("an ish whose chat takes no command gets the version to update to", () => {
  assert.equal(lacksCommands("The 'question' argument is required."), true);
  assert.equal(lacksCommands("No language model is set."), false);
  assert.ok(commandAdvice().includes(COMMANDS_AFTER));
});

test("the chips show each filter with a cross, the model, and the side", () => {
  const html = chipsHtml(
    { types: ["code"], labels: ["a<b"], under: "fw/" },
    "this machine",
    "this machine: fw",
    "haiku",
  );
  assert.ok(html.includes('<span class="fchip">type:code<a class="x" href="#" data-remove="type" data-value="code"'));
  assert.ok(html.includes('data-remove="label" data-value="a&lt;b"'));
  assert.ok(html.includes('data-remove="under" data-value="fw/"'));
  assert.ok(html.includes('data-remove="model" data-value="haiku"'));
  assert.ok(html.endsWith('<a class="side" href="#" data-action="side" title="this machine: fw">asks this machine</a>'));
  assert.equal(chipsHtml({ types: [], labels: [] }, "x", "y").match(/fchip/g), null);
});

test("the side chip names where the chat asks", () => {
  assert.equal(sideWord({ local: true }, "remote"), "this machine");
  // One wording: the name of the server stays in the title of the chip.
  assert.equal(sideWord(undefined, "auto", false), "the server");
  assert.equal(sideWord(undefined, "auto", true), "this machine");
  assert.equal(sideWord({ local: false }, "auto"), "the server");
  assert.equal(sideWord(undefined, "local"), "this machine");
  assert.equal(sideWord(undefined, "remote"), "the server");
  assert.equal(sideWord(undefined, "auto"), "this machine or the server");
});

test("a command sets one filter, and the view keeps the others", () => {
  const view = { types: ["code"], labels: ["fw"], under: "" };
  const held = { types: [], labels: ["spec"], under: "docs/" };
  assert.deepEqual(adopted(view, "label", held), { types: ["code"], labels: ["spec"], under: "" });
  assert.deepEqual(adopted(view, "type", held), { types: [], labels: ["fw"], under: "" });
  assert.deepEqual(adopted(view, "under", held), { types: ["code"], labels: ["fw"], under: "docs/" });
  assert.equal(withoutValue({ types: ["code", "doc"], labels: [] }, "type", "code"), "/type doc");
  assert.equal(withoutValue({ types: [], labels: ["a,b"] }, "label", "a,b"), "/label");
  assert.equal(withoutValue({ types: [], labels: [], under: "x/" }, "under", "x/"), "/under");
});

test("a path filter travels and shows like the others", () => {
  assert.deepEqual(filterArgs({ types: [], labels: [], under: "fw/" }), { under: "fw/" });
  assert.equal(filtersLine({ types: ["doc"], labels: [], under: "fw/" }), "type:doc under:fw/");
});

test("a selection is quoted with where it is, as code", () => {
  assert.equal(
    quoteSelection("src/a.py", 41, 48, "def f():\n    pass\n", "python"),
    "About src/a.py:41-48:\n```python\ndef f():\n    pass\n```\n\n",
  );
  assert.ok(quoteSelection("a.md", 3, 3, "x ``` y", "markdown").startsWith("About a.md:3:\n~~~markdown\n"));
  const long = quoteSelection("a.txt", 1, 900, "z".repeat(MAX_QUOTE + 10), "plaintext");
  assert.ok(long.includes(`${"z".repeat(MAX_QUOTE)}\n…\n`));
});

test("the script of the page is valid, and runs the functions the tests check", () => {
  const html = page("n0nce");
  const script = pageScript(html, "n0nce");
  // A syntax error in the page shows nothing in VS Code and fails no build.
  assert.doesNotThrow(() => new vm.Script(script));
  assert.ok(script.includes("function slashMatches("));
  assert.ok(script.includes("function slashHtml("));
  assert.ok(script.includes("function escapeHtml("));
  // The page gives each value that comes from the extension no way to run.
  assert.ok(!/ on[a-z]+="/.test(html));
  assert.ok(!/style="/.test(html));
});

test("a source with a credit shows it once below the sources, and Copy takes it along", () => {
  const credit = "Example Wiki, <b>CC BY 4.0</b>";
  const wiki = { n: 1, path: "wiki/a.md", type: "doc", symbol: "A", url: "", location: null, credit };
  const other = { ...wiki, n: 2, path: "wiki/b.md" };
  const read = parseReply(JSON.stringify({ chat: "c1", text: "See [1] [2].", cited: [wiki, other], searched: [] }));
  assert.equal(read.cited[0].credit, credit);
  const turn: Turn = { question: "why?", html: "<p>See</p>", cited: read.cited, searched: [] };
  const html = turnsHtml([turn], false);
  assert.equal(html.split("Credit: ").length, 2);
  assert.ok(html.includes("Credit: Example Wiki, &lt;b&gt;CC BY 4.0&lt;/b&gt;"));
  assert.equal(copyOf("See [1] [2].", read.cited), `See [1] [2].\n\nCredit: ${credit}\n`);
});

test("the card of a source whose original is a web page says that it opens the page", () => {
  const page = "https://wiki.example.com/pages/viewpage.action?pageId=12345";
  const wiki = { n: 1, path: "wiki/a.md", type: "doc", symbol: "A", url: "", location: null };
  const card = (more: object): string => {
    const read = parseReply(JSON.stringify({ chat: "c1", text: "See [1].", cited: [{ ...wiki, ...more }] }));
    return turnsHtml([{ question: "q", html: "<p>a [1]</p>", cited: read.cited, searched: [] }]);
  };
  assert.ok(card({ page }).includes('data-cite="1">Open the page</a>'));
  assert.ok(card({}).includes('data-cite="1">Open</a>'));
});

test("a source with no credit changes neither the page nor the copy", () => {
  const read = parseReply(TEXT);
  assert.equal(read.cited[0].credit, undefined);
  assert.equal(copyOf("It runs.", read.cited), "It runs.");
  const turn: Turn = { question: "why?", html: "<p>It runs</p>", cited: read.cited, searched: [] };
  assert.ok(!turnsHtml([turn], false).includes("redit"));
});

test("a kept answer shows its credit as a text, and keeps every other line", () => {
  const answer = [
    "# why?", "", "Credit: *you* [^1].", "", "## Sources", "", "[^1]: [a.md](https://x.invalid)",
    "", "Credit: *Wiki*, <b>CC BY 4.0</b> [x](https://e.invalid/a_b)", "", "## Follow-up searches", "", "Credit: *x*",
  ];
  const shown = withPlainCredits(answer.join("\n")).split("\n");
  const changed = shown.filter((line, index) => line !== answer[index]);
  assert.deepEqual(changed, [
    "Credit\\: \\*Wiki\\*\\, \\<b\\>CC BY 4\\.0\\<\\/b\\> \\[x\\]\\(https\\:\\/\\/e\\.invalid\\/a\\_b\\)",
  ]);
  assert.equal(withPlainCredits("# why?\n\nIt resets."), "# why?\n\nIt resets.");
});

test("a source has its buttons beside its link, and names itself to the menu of a right click", () => {
  const source = {
    n: 1, cited: true, path: "src/a.py", symbol: "f", type: "code", line: 12, last: 30, where: "", url: "",
  } as unknown as NonNullable<Turn["sources"]>[number];
  const html = turnsHtml([{ question: "why?", html: "<p>It resets.</p>", cited: [], searched: [], sources: [source] } as Turn]);
  assert.match(html, /<\/a><span class="row-actions"><button type="button" class="row-action" data-action="openSide" data-turn="0" data-source="0" title="Open to the side \(ctrl\+Enter on the source with the focus\)"/);
  assert.match(html, /data-action="copyPlace" data-turn="0" data-source="0" title="Copy path:line \(ctrl\+y on the source with the focus\)"/);
  const [, context] = /<div class="source" data-vscode-context="([^"]*)"/.exec(html) ?? [];
  assert.deepEqual(JSON.parse(context.replaceAll("&quot;", '"')), {
    webviewSection: "ish.row", preventDefaultContextMenuItems: true, ishView: "chat", turn: 0, source: 0,
  });
});
