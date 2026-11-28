window.esLogout = async function () {
  try {
    const csrfResponse = await fetch('/api/auth/csrf', { credentials: 'same-origin' });
    if (!csrfResponse.ok) throw new Error('Unable to prepare a secure sign-out request.');
    const { csrf_token: csrfToken } = await csrfResponse.json();
    const response = await fetch('/api/auth/logout', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'X-CSRF-Token': csrfToken }
    });
    if (!response.ok) throw new Error('Unable to sign out. Please try again.');
    window.location.assign('/');
  } catch (error) {
    window.alert(error.message || 'Unable to sign out. Please try again.');
  }
};
