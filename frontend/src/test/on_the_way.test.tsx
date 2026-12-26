import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { WayToModelServer } from "../components/WayToModelServer";
import { onTheWay } from "../lib/onTheWay";

const authority = { file: "E:/ForAI/tls/laboratory-authority.pem", sha256: "ab".repeat(32) };

describe("what the page says about the way to the model server", () => {
  it("marks an unencrypted address on a network, and only that", () => {
    for (const network of ["private", "public"]) {
      const said = onTheWay(false, network, null);
      expect(said.warning).toBe(true);
      expect(said.text).toContain("not encrypted");
      expect(said.text).toContain("pictures");
      expect(said.text).toContain("inference_ca_file");
    }
    // A file that is named changes nothing while the address is not an encrypted one.
    expect(onTheWay(false, "private", authority).warning).toBe(true);
    expect(onTheWay(false, "loopback", null)).toEqual({
      warning: false,
      text: "not encrypted, and it does not leave this machine",
    });
  });

  it("says against what an encrypted server's certificate is checked", () => {
    const named = onTheWay(true, "private", authority);
    expect(named.warning).toBe(false);
    expect(named.text).toContain("the file named below");
    const none = onTheWay(true, "private", null);
    expect(none.warning).toBe(false);
    expect(none.text).toContain("public certificate authority");
  });

  it("claims nothing about an address that is refused", () => {
    const said = onTheWay(null, "", authority);
    expect(said.warning).toBe(false);
    expect(said.text).toContain("nothing is sent");
    expect(said.text).not.toContain("encrypted");
  });

  it("shows the file and the hash of what was read from it, and marks only an open way", () => {
    const { rerender } = render(<WayToModelServer encrypted={true} network="private" authority={authority} />);
    expect(screen.getByText(authority.file)).toBeTruthy();
    expect(screen.getByText(authority.sha256)).toBeTruthy();
    expect(screen.getByText(/the file named below/).className).toBe("v");
    rerender(<WayToModelServer encrypted={false} network="private" authority={null} />);
    expect(screen.getByText("none named")).toBeTruthy();
    expect(screen.getByText(/cross the network as they are/).className).toBe("v way-open");
    expect(screen.queryByText(authority.sha256)).toBeNull();
  });
});
