// Витягує картки з ПЕРШОЇ сторінки результатів LinkedIn Jobs у браузері клієнта.
// Запускає агент через свій інструмент керування браузером на відкритій сторінці
// https://www.linkedin.com/jobs/search/?keywords=...&location=...&f_TPR=r86400&f_WT=2
// Тільки читання: нічого не натискає, не прокручує список і не відкриває вакансії.
// Верстка LinkedIn часто змінюється: якщо масив порожній, агент оновлює селектори за поточною сторінкою.
// Результат зберегти у файл і передати: python3 scripts/jobs.py import linkedin linkedin.json
(() => {
  const cards = document.querySelectorAll(
    'li[data-occludable-job-id], div.job-card-container[data-job-id], li.jobs-search-results__list-item'
  );
  const pick = (root, sels) => {
    for (const s of sels) {
      const el = root.querySelector(s);
      if (el && el.innerText.trim()) return el.innerText.trim().split('\n')[0];
    }
    return '';
  };
  const out = [];
  const seen = new Set();
  cards.forEach((li) => {
    const inner = li.querySelector('[data-job-id]');
    const id = li.getAttribute('data-occludable-job-id') || li.getAttribute('data-job-id') ||
      (inner && inner.getAttribute('data-job-id'));
    if (!id || seen.has(id)) return;
    const title = pick(li, ['a.job-card-list__title--link strong', 'a.job-card-list__title', '.job-card-list__title', 'a[href*="/jobs/view/"]']);
    if (!title) return;  // картка ще не відрендерена (lazy load)
    seen.add(id);
    out.push({
      id,
      url: 'https://www.linkedin.com/jobs/view/' + id + '/',
      title,
      company: pick(li, ['.artdeco-entity-lockup__subtitle', '.job-card-container__primary-description', '.job-card-container__company-name']),
      place: pick(li, ['.job-card-container__metadata-wrapper li', '.job-card-container__metadata-item', '.artdeco-entity-lockup__caption']),
    });
  });
  return JSON.stringify(out);
})();
