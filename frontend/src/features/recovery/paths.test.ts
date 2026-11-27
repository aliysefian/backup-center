import { breadcrumbs, coveredByAncestor, joinPath, toggleSelection } from "./paths";

describe("recovery path builder", () => {
  it("joins prefix and name without leading/trailing slashes", () => {
    expect(joinPath("", "media")).toBe("media");
    expect(joinPath("media/", "covers")).toBe("media/covers");
    expect(joinPath("/a/b", "c")).toBe("a/b/c");
  });
  it("selecting a directory removes selected descendants", () => {
    expect(toggleSelection(["media/a.jpg", "media/b.jpg", "databases/x"], "media")).toEqual(["databases/x", "media"]);
  });
  it("does not add a path already covered by an ancestor", () => {
    expect(toggleSelection(["media"], "media/a.jpg")).toEqual(["media"]);
    expect(coveredByAncestor(["media"], "media/a.jpg")).toBe(true);
    expect(coveredByAncestor(["media"], "media")).toBe(false);
    expect(coveredByAncestor(["media"], "media2/a")).toBe(false);
  });
  it("toggles off an existing selection", () => {
    expect(toggleSelection(["media"], "media")).toEqual([]);
  });
  it("builds breadcrumbs", () => {
    expect(breadcrumbs("media/covers")).toEqual([{ label: "media", path: "media" }, { label: "covers", path: "media/covers" }]);
  });
});
