import { render } from "@testing-library/react";
import { codeOf, holdsUnseen, pieces, selectedText, writtenOut } from "../lib/unseen";

const RLO = "\u202e";

describe("characters that cannot be seen", () => {
  it("are those that the report files write out, and no others", () => {
    // The ends of each range, and the neighbours that are left as stored
    // (forai/reports/render.py holds the same list; its test is in test_reports_statements.py).
    const written = ["\x00", "\x08", "\x0b", "\x0c", "\x0e", "\x1f", "\x7f", "\x9f", "\u061c", "\u200e",
      "\u200f", "\u202a", "\u202e", "\u2066", "\u2069", "\u{e0000}", "\u{e0001}", "\u{e007f}"];
    const left = ["\t", "\n", "\r", " ", "\xa0", "\xad", "\u061b", "\u200b", "\u200c", "\u200d", "\u2028",
      "\u202f", "\u2060", "\u2065", "\u206a", "\ufeff", "\u{e0080}", "é", "木", "\u{1f600}"];
    for (const char of written) expect([codeOf(char), holdsUnseen(char)]).toEqual([codeOf(char), true]);
    for (const char of left) expect([codeOf(char), holdsUnseen(char)]).toEqual([codeOf(char), false]);
    expect(writtenOut(`gnp${RLO}exe`)).toBe("gnp[U+202E]exe");
    expect(writtenOut("a\u{e0041}b")).toBe("a[U+E0041]b");
    expect(writtenOut("plain é 木")).toBe("plain é 木");
    expect(pieces(`${RLO}a${RLO}${RLO}b`)).toEqual([
      { text: "[U+202E]", char: RLO }, { text: "a" }, { text: "[U+202E]", char: RLO },
      { text: "[U+202E]", char: RLO }, { text: "b" }]);
  });

  it("are written out in every text an element is given, wherever it stands", () => {
    const errors = vi.spyOn(console, "error").mockImplementation(() => undefined);
    const names = [`one${RLO}`, "two", `\u200fthree`];
    const { container } = render(
      <div>
        <p data-testid="alone">{`gnp${RLO}exe`}</p>
        <p data-testid="mixed">before {`x\u2066y`} after <b>{`in${RLO}side`}</b></p>
        <ul>{names.map((name) => <li key={name}>{name}</li>)}</ul>
        <p data-testid="listed">{names}</p>
        <p data-testid="plain">nothing here: 100-200</p>
      </div>,
    );
    expect(container.textContent).not.toMatch(/[\u202e\u2066\u200f]/);
    const alone = container.querySelector('[data-testid="alone"]')!;
    expect(alone.textContent).toBe("gnp[U+202E]exe");
    const mark = alone.querySelector("span.unseen")!;
    expect(mark.textContent).toBe("[U+202E]");
    expect(mark.getAttribute("data-char")).toBe(RLO);
    expect(mark.getAttribute("title")).toBe("right-to-left override, written out");
    expect(container.querySelector('[data-testid="mixed"]')!.textContent).toBe(
      "before x[U+2066]y after in[U+202E]side");
    expect([...container.querySelectorAll("li")].map((li) => li.textContent)).toEqual([
      "one[U+202E]", "two", "[U+200F]three"]);
    expect(container.querySelector('[data-testid="listed"]')!.textContent).toBe("one[U+202E]two[U+200F]three");
    expect(container.querySelector('[data-testid="plain"]')!.querySelector("span")).toBeNull();
    expect(container.querySelectorAll("span.unseen")).toHaveLength(7);
    // A list of texts is still a list to React: nothing about missing keys.
    expect(errors).not.toHaveBeenCalled();
    errors.mockRestore();
  });

  it("are written out as text where only text can stand, and in what is spoken or hovered", () => {
    const { container } = render(
      <div>
        <select defaultValue="a"><option value="a">{`a${RLO}b`}</option></select>
        <button title={`open ${RLO}txt.exe`} aria-label={`label${RLO}`}>go</button>
        <img alt={`alt${RLO}`} />
        <input placeholder={`ph${RLO}`} defaultValue="" />
      </div>,
    );
    const option = container.querySelector("option")!;
    expect(option.textContent).toBe("a[U+202E]b");
    expect(option.querySelector("span")).toBeNull();
    const button = container.querySelector("button")!;
    expect(button.getAttribute("title")).toBe("open [U+202E]txt.exe");
    expect(button.getAttribute("aria-label")).toBe("label[U+202E]");
    expect(container.querySelector("img")!.getAttribute("alt")).toBe("alt[U+202E]");
    expect(container.querySelector("input")!.getAttribute("placeholder")).toBe("ph[U+202E]");
  });

  it("are left as they are in what the examiner types and in what a component is handed", () => {
    const seen: string[] = [];
    function Takes({ text, children }: { text: string; children: string }) {
      seen.push(text, children);
      return <em>{children}</em>;
    }
    const { container } = render(
      <div>
        <input value={`typed${RLO}`} readOnly />
        <textarea value={`area${RLO}`} readOnly />
        <Takes text={`prop${RLO}`}>{`child${RLO}`}</Takes>
      </div>,
    );
    expect(container.querySelector("input")!.value).toBe(`typed${RLO}`);
    expect(container.querySelector("textarea")!.value).toBe(`area${RLO}`);
    expect(seen).toEqual([`prop${RLO}`, `child${RLO}`]);
    expect(container.querySelector("em")!.textContent).toBe("child[U+202E]");
  });

  it("are put back in what is selected, so that a quotation stands in its record", () => {
    const { container } = render(<p>{`the file gnp${RLO}exe was sent`}</p>);
    const paragraph = container.querySelector("p")!;
    const selection = window.getSelection()!;
    selection.removeAllRanges();
    expect(selectedText()).toBe("");
    const range = document.createRange();
    range.selectNodeContents(paragraph);
    selection.addRange(range);
    expect(selectedText()).toBe(`the file gnp${RLO}exe was sent`);
    // A selection that ends inside the written-out character still takes the character.
    const inside = document.createRange();
    inside.setStart(paragraph.firstChild!, 9);
    inside.setEnd(paragraph.querySelector("span.unseen")!.firstChild!, 3);
    selection.removeAllRanges();
    selection.addRange(inside);
    expect(selectedText()).toBe(`gnp${RLO}`);
    selection.removeAllRanges();
  });
});
