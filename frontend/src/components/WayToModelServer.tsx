import { onTheWay, type Authority } from "../lib/onTheWay";

/** Two lines of the read-only policy: whether the way to the model server is encrypted,
 *  and the file its certificate is checked against, as the workbench read it at its start. */
export function WayToModelServer({
  encrypted,
  network,
  authority,
}: {
  encrypted: boolean | null;
  network: string;
  authority: Authority | null;
}) {
  const way = onTheWay(encrypted, network, authority);
  return (
    <>
      <div className="k">On the way to the model server</div>
      <div className={way.warning ? "v way-open" : "v"}>{way.text}</div>
      <div className="k">Certificate file for the model server</div>
      <div className="v">
        {authority ? (
          <>
            <span className="mono">{authority.file}</span>, read when the workbench started; SHA-256{" "}
            <span className="mono">{authority.sha256}</span>
          </>
        ) : (
          "none named"
        )}
      </div>
    </>
  );
}
