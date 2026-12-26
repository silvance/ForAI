// What happens to a request on its way to the model server, said from what the server of
// the workbench reports: whether the saved address is an encrypted one, the kind of network
// it is on, and the file that the configuration names for checking the server's certificate.

export interface Authority {
  file: string;
  sha256: string;
}

export interface OnTheWay {
  /** Whether the page marks the line as something to look at. */
  warning: boolean;
  text: string;
}

export function onTheWay(encrypted: boolean | null, network: string, authority: Authority | null): OnTheWay {
  // null where the saved address is one the workstation's policy refuses: nothing is sent to
  // it, and nothing is claimed about it.
  if (encrypted === null) return { warning: false, text: "nothing is sent: the saved address is not one that can be used" };
  if (encrypted) {
    return {
      warning: false,
      text: authority
        ? "encrypted; the server's certificate has to come from the file named below"
        : "encrypted; the server's certificate has to come from a public certificate authority (no file is named)",
    };
  }
  if (network === "loopback") return { warning: false, text: "not encrypted, and it does not leave this machine" };
  return {
    warning: true,
    text:
      "not encrypted: questions, the text of records and pictures cross the network as they are. " +
      "An encrypted address and inference_ca_file in the configuration file change that (DEPLOYMENT.md)",
  };
}
