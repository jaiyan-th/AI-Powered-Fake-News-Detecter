'use strict';

(() => {
  const TOKEN_KEY = 'verifynews-token';

  const byId = (id) => document.getElementById(id);

  // ---------------------------------------------------------------------------
  // 1. Landing Page Session State
  // ---------------------------------------------------------------------------
  const navGuest = byId('nav-guest');
  const navUser = byId('nav-user');
  const navUserName = byId('nav-user-name');
  const navSignout = byId('nav-signout');

  async function initLandingSession() {
    if (!navGuest || !navUser) return;
    const token = sessionStorage.getItem(TOKEN_KEY);
    if (!token) return;

    try {
      const response = await fetch('/api/v1/auth/me', {
        headers: {
          Accept: 'application/json',
          Authorization: 'Bearer ' + token,
        },
      });
      if (!response.ok) {
        if (response.status === 401) sessionStorage.removeItem(TOKEN_KEY);
        return;
      }
      const profile = await response.json();
      navUserName.textContent = profile.full_name || profile.email;
      navGuest.hidden = true;
      navUser.hidden = false;
    } catch {
      // Keep guest navigation if backend is unreachable
    }
  }

  if (navSignout) {
    navSignout.addEventListener('click', () => {
      sessionStorage.removeItem(TOKEN_KEY);
      navUser.hidden = true;
      navGuest.hidden = false;
    });
  }

  initLandingSession();

  // ---------------------------------------------------------------------------
  // 2. Password Visibility Toggle
  // ---------------------------------------------------------------------------
  document.querySelectorAll('[data-toggle-password]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const target = byId(btn.dataset.togglePassword);
      if (!target) return;
      const showing = target.type === 'text';
      target.type = showing ? 'password' : 'text';
      btn.setAttribute('aria-pressed', String(!showing));
      btn.setAttribute('aria-label', showing ? 'Show password' : 'Hide password');
      btn.textContent = showing ? 'Show' : 'Hide';
    });
  });

  // ---------------------------------------------------------------------------
  // 3. Post-Interaction Validation & Consistent ARIA Experience
  // ---------------------------------------------------------------------------
  const linkError = (el, shown) => {
    const errorId = el.dataset.error;
    if (!errorId) return;
    const ids = (el.getAttribute('aria-describedby') || '')
      .split(/\s+/)
      .filter((id) => id && id !== errorId);
    if (shown) ids.push(errorId);
    if (ids.length) el.setAttribute('aria-describedby', ids.join(' '));
    else el.removeAttribute('aria-describedby');
  };

  const announcer = document.createElement('div');
  announcer.setAttribute('aria-live', 'polite');
  announcer.classList.add('visually-hidden');
  document.body.append(announcer);
  let announceTimer;
  let announcedField;

  const spokenText = (node) => {
    const copy = node.cloneNode(true);
    copy.querySelectorAll('[aria-hidden="true"]').forEach((n) => n.remove());
    copy.querySelectorAll('[role="img"][aria-label]').forEach((n) => {
      n.replaceWith(`${n.getAttribute('aria-label')}: `);
    });
    return copy.textContent.replace(/\s+/g, ' ').trim();
  };

  const announceError = (el) => {
    const error = byId(el.dataset.error);
    if (!error) return;
    const label = el.labels?.[0] ? `${spokenText(el.labels[0])}: ` : '';
    clearTimeout(announceTimer);
    announcer.textContent = '';
    announcedField = el;
    announceTimer = setTimeout(() => {
      announcer.textContent = label + spokenText(error);
    }, 500);
  };

  const supportsUserInvalid = CSS.supports('selector(:user-invalid)');
  const dirtyState = new WeakMap();
  const flagged = new WeakSet();
  const announced = new WeakSet();

  const syncAria = (el, announce = false) => {
    if (!el.matches?.('input, select, textarea')) return;
    const invalid = supportsUserInvalid
      ? el.matches(':user-invalid')
      : el.classList.contains('user-invalid-fallback');

    if (invalid) {
      if (announce && !announced.has(el)) {
        announceError(el);
        announced.add(el);
      }
      el.setAttribute('aria-invalid', 'true');
      linkError(el, true);
      flagged.add(el);
    } else if (flagged.has(el) || el.getAttribute('aria-invalid') !== 'true') {
      el.setAttribute('aria-invalid', 'false');
      linkError(el, false);
      flagged.delete(el);
      announced.delete(el);
      if (announcedField === el) {
        clearTimeout(announceTimer);
        announcer.textContent = '';
      }
    }
  };

  const authForm = document.querySelector('.auth-form');
  if (authForm) {
    authForm.querySelectorAll('input').forEach((el) => syncAria(el));

    if (!supportsUserInvalid) {
      const updateFallback = (input, announce = false) => {
        const isValid = input.validity.valid;
        input.classList.toggle('user-invalid-fallback', !isValid);
        input.classList.toggle('user-valid-fallback', isValid);
        syncAria(input, announce);
      };

      authForm.addEventListener('blur', (e) => {
        const input = e.target;
        if (!input.checkValidity) return;
        const state = dirtyState.get(input) || { hasInteracted: false, hasBlurred: false };
        state.hasBlurred = true;
        dirtyState.set(input, state);
        if (state.hasInteracted) updateFallback(input, true);
      }, true);

      authForm.addEventListener('input', (e) => {
        const input = e.target;
        if (!input.checkValidity) return;
        const state = dirtyState.get(input) || { hasInteracted: false, hasBlurred: false };
        state.hasInteracted = true;
        dirtyState.set(input, state);
        if (state.hasBlurred) updateFallback(input, false);
      });

      authForm.addEventListener('invalid', (e) => {
        const input = e.target;
        dirtyState.set(input, { hasInteracted: true, hasBlurred: true });
        announced.add(input);
        updateFallback(input, false);
      }, true);
    } else {
      authForm.addEventListener('blur', (e) => syncAria(e.target, true), true);
      authForm.addEventListener('input', (e) => {
        if (e.target.hasAttribute('aria-invalid')) syncAria(e.target);
      });
      authForm.addEventListener('invalid', (e) => {
        announced.add(e.target);
        syncAria(e.target);
      }, true);
    }
  }

  // ---------------------------------------------------------------------------
  // 4. Sign In & Sign Up Submission
  // ---------------------------------------------------------------------------
  async function handleAuthSubmit(form, endpoint, isRegister) {
    const submitBtn = byId('auth-submit');
    const errorBanner = byId('auth-error');
    const idleLabel = isRegister ? 'Create account' : 'Sign in';
    const busyLabel = isRegister ? 'Creating account…' : 'Signing in…';

    errorBanner.hidden = true;
    errorBanner.textContent = '';

    if (!form.checkValidity()) {
      const firstInvalid = form.querySelector(':invalid');
      if (firstInvalid) firstInvalid.focus();
      return;
    }

    const body = {
      email: byId('email').value.trim(),
      password: isRegister ? byId('new-password').value : byId('password').value,
    };
    if (isRegister) {
      body.full_name = byId('full-name').value.trim();
    }

    submitBtn.disabled = true;
    submitBtn.textContent = busyLabel;

    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 15000);

    try {
      const response = await fetch('/api/v1/auth/' + endpoint, {
        method: 'POST',
        headers: {
          Accept: 'application/json',
          'Content-Type': 'application/json',
        },
        body: JSON.stringify(body),
        signal: controller.signal,
      });

      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        const detail = Array.isArray(data.detail) ? data.detail[0]?.msg : data.detail;
        throw new Error(data.message || detail || 'Authentication failed. Please try again.');
      }

      sessionStorage.setItem(TOKEN_KEY, data.access_token);
      window.location.assign('/app');
    } catch (err) {
      errorBanner.textContent =
        err.name === 'AbortError'
          ? 'The request timed out. Please try again.'
          : err.message || 'Network error. Check your connection and try again.';
      errorBanner.hidden = false;
    } finally {
      clearTimeout(timer);
      submitBtn.disabled = false;
      submitBtn.textContent = idleLabel;
    }
  }

  const signinForm = byId('signin-form');
  if (signinForm) {
    signinForm.addEventListener('submit', (e) => {
      e.preventDefault();
      handleAuthSubmit(signinForm, 'login', false);
    });
  }

  const signupForm = byId('signup-form');
  if (signupForm) {
    signupForm.addEventListener('submit', (e) => {
      e.preventDefault();
      handleAuthSubmit(signupForm, 'register', true);
    });
  }
})();
