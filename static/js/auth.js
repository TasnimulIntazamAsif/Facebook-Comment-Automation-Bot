// Helpers for the login / signup pages

/** Only follow ?next= to a path on this site (never to another domain) */
function safeNext() {
  const next = new URLSearchParams(location.search).get('next') || '';
  return next.startsWith('/') && !next.startsWith('//') && !next.startsWith('/\\') ? next : '';
}

function afterLogin(me) {
  if (me.status !== 'active') {
    location.href = '/pending';
    return;
  }
  const home = me.role === 'admin' ? '/admin/dashboard' : '/app';
  const next = safeNext();
  // Don't send a normal user to an admin page they can't open
  location.href = next && !(next.startsWith('/admin') && me.role !== 'admin') ? next : home;
}

/** Show the Google Sign-In button if a client id is configured */
async function setupGoogle(buttonId, blockId, text) {
  let cfg;
  try { cfg = await api('/auth/config', {auth: false}); } catch (e) { return; }
  if (!cfg.google_client_id) return;
  const s = document.createElement('script');
  s.src = 'https://accounts.google.com/gsi/client?hl=en';  // button text in English, like the rest of the site
  s.async = true;
  s.onload = () => {
    google.accounts.id.initialize({
      client_id: cfg.google_client_id,
      callback: async resp => {
        hideAlert('alert');
        try {
          afterLogin(await api('/auth/google', {auth: false, json: {credential: resp.credential}}));
        } catch (err) {
          showAlert('alert', err.message);
        }
      },
    });
    google.accounts.id.renderButton($(buttonId), {theme: isDark() ? 'filled_black' : 'outline', size: 'large', text, shape: 'pill', width: 300, locale: 'en'});
    $(blockId).style.display = 'block';
  };
  document.head.appendChild(s);
}
