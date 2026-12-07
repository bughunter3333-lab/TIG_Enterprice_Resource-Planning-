/**
 * Signing in: straight in on a password, a code check for an account with a
 * second factor, and — for an admin who has none yet — setting one up before
 * going in (backend app/core/two_factor.py; spec 2026-11-27-admin-two-factor).
 */
import { screen, fireEvent, waitFor } from '@testing-library/react';
import { renderWithQuery } from '../test/renderWithQuery';
import { auth } from '../api';
import LoginScreen from '../LoginScreen';

vi.mock('../api', () => ({
  auth: {
    login: vi.fn(),
    verify2fa: vi.fn(),
    setup2faAtSignIn: vi.fn(),
    confirm2faAtSignIn: vi.fn(),
    logout: vi.fn(),
    me: vi.fn(),
  },
}));

const ADMIN = { id: 1, username: 'boss', full_name: 'The Boss', role: 'admin', totp_enabled: true, must_change_password: false };
const SETUP = { qr_code: 'iVBORw0KGgo=', secret: 'JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP' };

let onLogin;
beforeEach(() => {
  vi.clearAllMocks();
  onLogin = vi.fn();
  renderWithQuery(<LoginScreen onLogin={onLogin} />);
});

const signIn = () => {
  fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'boss' } });
  fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'Original1pw' } });
  fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));
};
const enter = (code) => fireEvent.change(screen.getByLabelText('Six digit authentication code'), { target: { value: code } });
const activate = () => fireEvent.click(screen.getByRole('button', { name: 'Activate' }));

describe('an admin with no second factor yet', () => {
  beforeEach(() => {
    auth.login.mockResolvedValue({ requires_2fa: false, requires_2fa_setup: true });
    auth.setup2faAtSignIn.mockResolvedValue(SETUP);
  });

  test('is shown the code to scan, the key to type, and what to do, in one line', async () => {
    signIn();
    expect(await screen.findByRole('heading', { name: 'Set up two-factor sign-in' })).toBeInTheDocument();
    expect(screen.getByText('Scan with an authenticator app, then enter the 6-digit code.')).toBeInTheDocument();
    const qr = await screen.findByRole('img', { name: 'Two-factor setup QR code' });
    expect(qr).toHaveAttribute('src', `data:image/png;base64,${SETUP.qr_code}`);
    // In fours, for reading off the screen; marked so a crash report never shows it.
    const key = screen.getByText('JBSW Y3DP EHPK 3PXP JBSW Y3DP EHPK 3PXP');
    expect(key).toHaveAttribute('data-sensitive');
    expect(qr).toHaveAttribute('data-sensitive');
    expect(auth.setup2faAtSignIn).toHaveBeenCalledTimes(1);
    expect(onLogin).not.toHaveBeenCalled();
  });

  test('the right code signs them in as a normal sign-in does', async () => {
    auth.confirm2faAtSignIn.mockResolvedValue({ user: ADMIN });
    signIn();
    await screen.findByRole('img', { name: 'Two-factor setup QR code' });
    expect(screen.getByRole('button', { name: 'Activate' })).toBeDisabled();
    enter('123456');
    activate();
    await waitFor(() => expect(onLogin).toHaveBeenCalledWith(ADMIN));
    expect(auth.confirm2faAtSignIn).toHaveBeenCalledWith('123456');
  });

  test('a wrong code is shown, and they can try again', async () => {
    auth.confirm2faAtSignIn
      .mockRejectedValueOnce(Object.assign(new Error('That code is not right. Enter the code the app shows now.'), { status: 400 }))
      .mockResolvedValueOnce({ user: ADMIN });
    signIn();
    await screen.findByRole('img', { name: 'Two-factor setup QR code' });
    enter('000000');
    activate();
    expect(await screen.findByRole('alert')).toHaveTextContent('That code is not right.');
    expect(screen.getByLabelText('Six digit authentication code')).toHaveValue('');
    expect(onLogin).not.toHaveBeenCalled();
    enter('654321');
    activate();
    await waitFor(() => expect(onLogin).toHaveBeenCalledWith(ADMIN));
  });

  test('a sign-in that took too long says so, and they go back to sign in again', async () => {
    auth.logout.mockResolvedValue({ ok: true });
    auth.setup2faAtSignIn.mockRejectedValue(Object.assign(new Error('Signing in took too long. Sign in again to set up two-factor.'), { status: 401 }));
    signIn();
    expect(await screen.findByRole('alert')).toHaveTextContent('Signing in took too long.');
    expect(screen.getByRole('button', { name: 'Activate' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Back to sign in' }));
    expect(await screen.findByRole('heading', { name: 'Sign in' })).toBeInTheDocument();
    expect(screen.getByLabelText('Password')).toHaveValue('');
  });

  // The setup cookie needs no code to bind an authenticator and sign in, so
  // leaving the step ends it on the server too, not only on the screen.
  test('going back to sign in signs the half-done attempt out', async () => {
    auth.logout.mockResolvedValue({ ok: true });
    signIn();
    await screen.findByRole('img', { name: 'Two-factor setup QR code' });
    fireEvent.click(screen.getByRole('button', { name: 'Back to sign in' }));
    expect(await screen.findByRole('heading', { name: 'Sign in' })).toBeInTheDocument();
    expect(auth.logout).toHaveBeenCalledTimes(1);
  });

  test('and goes back to sign in even when signing out fails', async () => {
    auth.logout.mockRejectedValue(new Error('Could not reach the server'));
    signIn();
    await screen.findByRole('img', { name: 'Two-factor setup QR code' });
    fireEvent.click(screen.getByRole('button', { name: 'Back to sign in' }));
    expect(await screen.findByRole('heading', { name: 'Sign in' })).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });
});

test('the sign-in card offers no setup of its own: it needs a session the card never has', () => {
  expect(screen.queryByRole('button', { name: /set up two-factor/i })).not.toBeInTheDocument();
});

test('an account with a second factor is asked for its code, as before', async () => {
  auth.login.mockResolvedValue({ requires_2fa: true });
  auth.verify2fa.mockResolvedValue({ user: ADMIN });
  signIn();
  expect(await screen.findByRole('heading', { name: 'Verify it’s you' })).toBeInTheDocument();
  enter('123456');
  fireEvent.click(screen.getByRole('button', { name: 'Verify' }));
  await waitFor(() => expect(onLogin).toHaveBeenCalledWith(ADMIN));
  expect(auth.setup2faAtSignIn).not.toHaveBeenCalled();
});

test('anyone else goes straight in on a password', async () => {
  const staff = { ...ADMIN, role: 'staff', totp_enabled: false };
  auth.login.mockResolvedValue({ requires_2fa: false, user: staff });
  signIn();
  await waitFor(() => expect(onLogin).toHaveBeenCalledWith(staff));
  expect(auth.setup2faAtSignIn).not.toHaveBeenCalled();
});
