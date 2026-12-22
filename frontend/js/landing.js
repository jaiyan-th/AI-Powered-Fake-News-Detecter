'use strict';

(() => {
  // 1. Split Product Tour Accordion + Preview Switcher
  const tourItems = [...document.querySelectorAll('.tour-item')];
  const preview = document.getElementById('tour-preview');
  const tourData = {
    '1': {
      kicker: 'Step 01 · Input',
      title: 'Start with a headline or a link',
      body: 'Paste a short claim, a forwarded message, or a public news URL. Switch modes anytime without losing your place.',
      pills: ['Claim text mode', 'Article URL mode', 'Built-in samples'],
    },
    '2': {
      kicker: 'Step 02 · Discovery',
      title: 'Cross-reference live reporting',
      body: 'Verify With Me searches current news providers, RSS feeds, and web reporting to gather relevant coverage.',
      pills: ['Live news feeds', 'Duplicate filtering', 'Source attribution'],
    },
    '3': {
      kicker: 'Step 03 · Analysis',
      title: 'Compare supporting and conflicting sources',
      body: 'Each retrieved passage is sorted by whether it supports the claim, contradicts it, or adds background context.',
      pills: ['Supports', 'Provides context', 'Contradicts'],
    },
    '4': {
      kicker: 'Step 04 · Report',
      title: 'Review the verdict and read the sources',
      body: 'Get a clearly labeled verdict, plain-language summary, noted limitations, and direct links so you can judge for yourself.',
      pills: ['Copy & print', 'Share report', 'Saved in History'],
    },
  };

  function renderPreview(stepKey) {
    if (!preview || !tourData[stepKey]) return;
    const item = tourData[stepKey];
    const card = document.createElement('div');
    card.className = 'preview-card';

    const kicker = document.createElement('span');
    kicker.className = 'eyebrow';
    kicker.textContent = item.kicker;

    const h4 = document.createElement('h4');
    h4.textContent = item.title;

    const p = document.createElement('p');
    p.textContent = item.body;

    const meta = document.createElement('div');
    meta.className = 'preview-meta';
    item.pills.forEach((label) => {
      const pill = document.createElement('span');
      pill.className = 'preview-pill';
      pill.textContent = label;
      meta.append(pill);
    });

    card.append(kicker, h4, p, meta);
    preview.replaceChildren(card);
  }

  tourItems.forEach((item) => {
    const trigger = item.querySelector('.tour-trigger');
    const panel = item.querySelector('.tour-panel');
    if (!trigger || !panel) return;
    trigger.addEventListener('click', () => {
      const stepKey = item.dataset.step;
      tourItems.forEach((other) => {
        const active = other === item;
        other.classList.toggle('is-active', active);
        const btn = other.querySelector('.tour-trigger');
        const body = other.querySelector('.tour-panel');
        if (btn) btn.setAttribute('aria-expanded', String(active));
        if (body) body.hidden = !active;
      });
      renderPreview(stepKey);
    });
  });

  // 2. FAQ Category Pills
  const pills = [...document.querySelectorAll('.faq-pill')];
  const faqs = [...document.querySelectorAll('.faq-item')];
  pills.forEach((pill) => {
    pill.addEventListener('click', () => {
      const cat = pill.dataset.category || 'all';
      pills.forEach((p) => {
        const active = p === pill;
        p.classList.toggle('is-active', active);
        p.setAttribute('aria-pressed', String(active));
      });
      faqs.forEach((faq) => {
        const match = cat === 'all' || faq.dataset.category === cat;
        faq.hidden = !match;
        if (!match) faq.open = false;
      });
    });
  });

  // 3. Active Header Nav Underline on Scroll
  const navLinks = [...document.querySelectorAll('.nav-links a[href^="#"]')];
  if (navLinks.length && 'IntersectionObserver' in window) {
    const map = new Map();
    navLinks.forEach((link) => {
      const target = document.querySelector(link.getAttribute('href'));
      if (target) map.set(target, link);
    });
    const navObserver = new IntersectionObserver(
      (entries) => {
        entries.forEach((entry) => {
          if (entry.isIntersecting) {
            navLinks.forEach((l) => l.classList.remove('is-active'));
            const active = map.get(entry.target);
            if (active) active.classList.add('is-active');
          }
        });
      },
      { rootMargin: '-30% 0px -55% 0px' }
    );
    map.forEach((_, section) => navObserver.observe(section));
  }
})();
