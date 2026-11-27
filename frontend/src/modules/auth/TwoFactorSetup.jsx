import { useEffect, useRef, useState } from 'react';
import { auth } from '../../api';
import '../../LoginScreen.css';

// Read off the screen in fours, as authenticator apps show a key.
const inFours = (secret) => (secret.match(/.{1,4}/g) ?? []).join(' ');

/**
 * The last step of signing in for an account that must have a second factor
 * and has none yet — an admin (backend app/core/two_factor.py; spec
 * docs/superpowers/specs/2026-11-27-admin-two-factor.md). The password was
 * right; the server holds a short-lived cookie that does two things only: hand
 * out a code to scan (asked for once, on arriving here) and take the first code
 * from it back, which signs the person in. `onDone(user)` is then what a normal
 * sign-in does; `onBack` is for starting again.
 *
 * Rendered inside the sign-in card, after a sign-in (LoginScreen) or after
 * choosing one's own password (ChoosePasswordScreen).
 */
export default function TwoFactorSetup({ onDone, onBack }) {
  const [setup, setSetup] = useState(null);
  const [code, setCode] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  // Asked for once: each ask makes a new secret, and a second would leave the
  // one on screen not the one the server holds.
  const asked = useRef(false);

  useEffect(() => {
    if (asked.current) return;
    asked.current = true;
    auth.setup2faAtSignIn()
      .then(setSetup)
      .catch((err) => setError(err.message))
      .finally(() => setLoading(false));
  }, []);

  const confirm = async (e) => {
    e.preventDefault();
    setError('');
    setLoading(true);
    try {
      const res = await auth.confirm2faAtSignIn(code);
      onDone(res.user);
    } catch (err) {
      setError(err.message);
      setCode('');
      setLoading(false);
    }
  };

  return (
    <form onSubmit={confirm}>
      <header className="signin-head">
        <div className="signin-brand">
          <span className="signin-mark" aria-hidden="true">TIG</span>
          <span className="signin-product">Total Image</span>
        </div>
        <h1>Set up two-factor sign-in</h1>
        <p>Scan with an authenticator app, then enter the 6-digit code.</p>
      </header>

      {setup && (
        <>
          <div className="signin-qr">
            <img data-sensitive src={`data:image/png;base64,${setup.qr_code}`} alt="Two-factor setup QR code" width={168} height={168} />
          </div>
          <p className="signin-note signin-key-note">Can’t scan it? Type this key into the app instead:</p>
          <code data-sensitive className="signin-key">{inFours(setup.secret)}</code>
        </>
      )}

      {error && (
        <div className="signin-error" role="alert">
          <svg width="16" height="16" fill="none" viewBox="0 0 24 24" stroke="currentColor" aria-hidden="true">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2}
              d="M12 9v2m0 4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z" />
          </svg>
          <span>{error}</span>
        </div>
      )}

      <input
        type="text" inputMode="numeric" value={code}
        onChange={(e) => setCode(e.target.value.replace(/\D/g, '').slice(0, 6))}
        placeholder="000000" maxLength={6} autoFocus autoComplete="one-time-code"
        className="signin-code" aria-label="Six digit authentication code"
      />
      <div className="signin-pips" aria-hidden="true">
        {[0, 1, 2, 3, 4, 5].map((i) => <i key={i} className={i < code.length ? 'on' : undefined} />)}
      </div>
      <button type="submit" className="signin-btn" disabled={loading || !setup || code.length !== 6}>
        {loading && setup ? <><span className="signin-spinner" aria-hidden="true" />Activating</> : 'Activate'}
      </button>
      <button type="button" className="signin-link" onClick={onBack}>Back to sign in</button>
    </form>
  );
}
