// Testar hur beskrivningar formateras. Kör: node --test tests/frontend/*.test.mjs
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

// Precis så mycket DOM som h() behöver. innerHTML finns inte med flit.
class Node {}
class Text extends Node {
  constructor(text) { super(); this.text = text; }
  get html() { return this.text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;"); }
}
class Element extends Node {
  constructor(tag) { super(); this.tagName = tag.toUpperCase(); this.childNodes = []; this.attrs = {}; }
  set className(v) { this.attrs.class = v; }
  setAttribute(k, v) { this.attrs[k] = v; }
  append(...nodes) { this.childNodes.push(...nodes); }
  get inner() { return this.childNodes.map((n) => n.html).join(""); }
  get html() {
    const tag = this.tagName.toLowerCase();
    const attrs = Object.entries(this.attrs).map(([k, v]) => ` ${k}="${v}"`).join("");
    return tag === "br" || tag === "hr" ? `<${tag}>` : `<${tag}${attrs}>${this.inner}</${tag}>`;
  }
}
globalThis.Node = Node;
globalThis.HTMLElement = class {};
globalThis.customElements = { define() {} };
globalThis.document = { createElement: (t) => new Element(t), createTextNode: (t) => new Text(t) };

const source = await readFile(
  new URL("../../custom_components/blueprint_store/frontend/blueprint-store-panel.js", import.meta.url), "utf8");
const { renderDescription } = await import(`data:text/javascript;base64,${Buffer.from(source).toString("base64")}`);

const render = (text) => renderDescription(text).inner;
const a = (url, text) => `<a href="${url}" title="${url}" target="_blank" rel="noopener noreferrer">${text}</a>`;

const cases = {
  "rubriker": ["# Ett\n## Två\ntext", "<h4>Ett</h4><h5>Två</h5><p>text</p>"],
  "radbrytningar behålls": ["ett\ntvå\n\ntre", "<p>ett<br>två</p><p>tre</p>"],
  "nästlad lista": ["- a\n  - b\n- c", "<ul><li>a<ul><li>b</li></ul></li><li>c</li></ul>"],
  "numrerad lista": ["2. a\n3. b", '<ol start="2"><li>a</li><li>b</li></ol>'],
  "fetstil och kursiv": ["**a** och *b*", "<p><strong>a</strong> och <em>b</em></p>"],
  "understreck i namn": ["sensor.my_motion_sensor", "<p>sensor.my_motion_sensor</p>"],
  "länk": ["[här](https://a.se/x_(y))", `<p>${a("https://a.se/x_(y)", "här")}</p>`],
  "naken adress": ["Se https://a.se/b.", `<p>Se ${a("https://a.se/b", "https://a.se/b")}.</p>`],
  "bild blir länk": ["![Logga](https://a.se/b.png)", `<p>${a("https://a.se/b.png", "🖼 Logga")}</p>`],
  "bild i länk": ["[![Hem](https://a.se/b.png)](https://a.se/)", `<p>${a("https://a.se/", "Hem")}</p>`],
  "röstmening är ingen länk": ["[lampan](på|av)", "<p>[lampan](på|av)</p>"],
  "kodblock": ["```yaml\na: **b**\n<br>\n```", "<pre><code>a: **b**\n&lt;br&gt;</code></pre>"],
  "kodblock på en rad": ["```a b```\n\n## Efter", "<p><code>a b</code></p><h5>Efter</h5>"],
  "tabell": ["|A|B|\n|-|-|\n|1||", '<div class="table"><table><thead><tr><th>A</th><th>B</th></tr></thead>'
    + "<tbody><tr><td>1</td><td></td></tr></tbody></table></div>"],
  "html-lista": ["<ul><li>a</li><li><b>b</b></li></ul>", "<ul><li>a</li><li><strong>b</strong></li></ul>"],
  "utfällbar del": ["<details><summary>Mer</summary>\n\n- a\n</details>",
    "<details><summary>Mer</summary><ul><li>a</li></ul></details>"],
  "okänd tagg är text": ["notify.<din_telefon>", "<p>notify.&lt;din_telefon&gt;</p>"],
};
for (const [name, [input, expected]] of Object.entries(cases)) {
  test(name, () => assert.equal(render(input), expected));
}

test("inget från beskrivningen kan köras", () => {
  for (const evil of [
    "<script>alert(1)</script>", "<img src=x onerror=alert(1)>", "<svg onload=alert(1)>",
    "<b onclick=alert(1)>x</b>", "[x](javascript:alert(1))", '<a href="javascript:alert(1)">x</a>',
    "<javascript:alert(1)>", "[x](data:text/html,hej)", "<iframe src=https://a.se></iframe>",
    "&lt;script&gt;alert(1)&lt;/script&gt;",
  ]) {
    const html = render(evil);
    assert.doesNotMatch(html, /<(script|img|svg|iframe|a)\b/, evil);
    assert.doesNotMatch(html, /<[^>]*\son\w+=/, evil);
  }
});

test("för lång text visas oformaterad", () => {
  assert.equal(renderDescription("# a\n".repeat(10000)).attrs.class, "desc plain");
});
