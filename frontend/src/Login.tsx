import { type FormEvent, useState } from "react";
import { Logo } from "./parts";

interface Props {
  message: string | null;
  onSubmit: (key: string, remember: boolean) => Promise<string | null>;
}

export function Login({ message, onSubmit }: Props) {
  const [key, setKey] = useState("");
  const [remember, setRemember] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState(message);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (key.trim() === "") {
      setProblem("Enter the API key.");
      return;
    }
    setBusy(true);
    const result = await onSubmit(key.trim(), remember);
    if (result !== null) {
      setProblem(result);
      setBusy(false);
    }
  }

  return (
    <main className="login">
      <h1 className="wordmark">
        <Logo size={40} />
        GPUQueue
      </h1>
      <form onSubmit={submit} noValidate>
        <label htmlFor="key">API key</label>
        <input
          id="key"
          type="password"
          autoComplete="off"
          autoFocus
          value={key}
          onChange={(event) => setKey(event.target.value)}
          aria-describedby="key-help"
          aria-invalid={problem !== null}
        />
        {problem && (
          <p className="problem" role="alert">
            {problem}
          </p>
        )}
        <label className="check">
          <input
            type="checkbox"
            checked={remember}
            onChange={(event) => setRemember(event.target.checked)}
          />
          Stay signed in on this computer
        </label>
        <button type="submit" disabled={busy}>
          Sign in
        </button>
        <p id="key-help" className="quiet">
          The daemon keeps its key in a file. To see it, run this as the user the daemon runs as:
        </p>
        <pre>cat ~/.local/share/gpuqueue/api_key</pre>
      </form>
    </main>
  );
}
