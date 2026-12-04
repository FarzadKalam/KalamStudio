import { FormEvent, useEffect, useState } from 'react';
import { AiProviderKeys, manageAiProviderKeys } from './api';
import './aiProviderKeys.css';

export function AiProviderKeysPanel({ telegramInitData, onChanged }: {
  telegramInitData?: string; onChanged: () => void;
}) {
  const [catalog, setCatalog] = useState<AiProviderKeys>();
  const [provider, setProvider] = useState('avalai');
  const [label, setLabel] = useState('');
  const [token, setToken] = useState('');
  const [activate, setActivate] = useState(true);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [deleting, setDeleting] = useState('');
  const [revealed, setRevealed] = useState<{ id: string; value: string }>();

  useEffect(() => {
    let current = true;
    setLoading(true);
    void manageAiProviderKeys(telegramInitData, 'list')
      .then(result => { if (current) setCatalog(result); })
      .catch(() => { if (current) setError('دریافت کلیدها ناموفق بود. دوباره تلاش کنید.'); })
      .finally(() => { if (current) setLoading(false); });
    return () => { current = false; };
  }, [telegramInitData]);

  useEffect(() => {
    if (!revealed) return;
    const timer = window.setTimeout(() => setRevealed(undefined), 30_000);
    const hide = () => { if (document.hidden) setRevealed(undefined); };
    document.addEventListener('visibilitychange', hide);
    return () => { window.clearTimeout(timer); document.removeEventListener('visibilitychange', hide); };
  }, [revealed]);

  const selected = catalog?.providers.find(item => item.id === provider);
  async function run(action: 'add' | 'activate' | 'delete' | 'reveal' | 'list', keyId = '') {
    if (busy) return;
    setBusy(true); setError(''); setMessage(''); setRevealed(undefined); setDeleting('');
    try {
      const result = await manageAiProviderKeys(telegramInitData, action, {
        provider, keyId, ...(action === 'add' ? { label, apiKey: token, activate: String(activate) } : {}),
      });
      if (!result) throw new Error('ارتباط با تنظیمات برقرار نشد.');
      if (action === 'reveal' && result.apiKey) setRevealed({ id: keyId, value: result.apiKey });
      else {
        setCatalog(result);
        if (action !== 'list') {
          setToken(''); setLabel(''); onChanged();
          setMessage(action === 'add' ? 'کلید ثبت شد.' : action === 'delete' ? 'کلید از استودیو حذف شد.' : 'کلید فعال تغییر کرد.');
        }
      }
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'عملیات کلید ناموفق بود.'); }
    finally { setBusy(false); }
  }

  function submit(event: FormEvent) { event.preventDefault(); void run('add'); }

  return <section className="provider-key-panel" aria-labelledby="provider-keys-title">
    <h3 id="provider-keys-title">کلیدهای سرویس‌دهنده‌های هوش مصنوعی</h3>
    <p className="hint">کلیدهای AvalAI و تارس را اینجا مدیریت کنید. کلید فعال برای درخواست‌های جدید همان سرویس استفاده می‌شود.</p>
    {error && <p role="alert">{error}</p>}
    {message && <p role="status">{message}</p>}
    <div className="provider-key-toolbar">
      <label>سرویس‌دهنده
        <select value={provider} disabled={busy || loading} onChange={event => {
          setProvider(event.target.value); setToken(''); setLabel(''); setRevealed(undefined); setDeleting(''); setError(''); setMessage('');
        }}>
          {catalog?.providers.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
        </select>
      </label>
      <button type="button" disabled={busy || loading} onClick={() => void run('list')}>به‌روزرسانی کلیدها</button>
    </div>
    {loading ? <p role="status">در حال دریافت کلیدها…</p> : <>
      {selected?.keys.length === 0 && <p className="hint">برای این سرویس هنوز کلیدی ثبت نشده است.</p>}
      {selected?.keys.map(key => <article className="provider-key-row" key={key.id}>
        <div><b>{key.label}</b> <span>{key.active ? 'فعال' : 'غیرفعال'}</span></div>
        <small className="hint">{key.source === 'environment' ? 'ثبت‌شده در تنظیمات سرور' : 'ثبت‌شده در استودیو'}</small>
        <code dir="ltr">{key.masked}</code>
        <div className="provider-key-actions">
          {!key.active && <button type="button" disabled={busy} onClick={() => void run('activate', key.id)}>فعال‌کردن</button>}
          <button type="button" disabled={busy} onClick={() => revealed?.id === key.id ? setRevealed(undefined) : void run('reveal', key.id)}>
            {revealed?.id === key.id ? 'پنهان‌کردن' : 'نمایش کلید'}
          </button>
          <button type="button" disabled={busy} onClick={() => { setDeleting(key.id); setRevealed(undefined); }}>حذف از استودیو</button>
        </div>
        {revealed?.id === key.id && <div className="provider-key-reveal">
          <label>کلید کامل؛ پس از ۳۰ ثانیه پنهان می‌شود<input dir="ltr" readOnly value={revealed.value} autoComplete="off" spellCheck={false} /></label>
          <button type="button" onClick={() => {
            void navigator.clipboard.writeText(revealed.value).then(() => setMessage('کلید کپی شد.')).catch(() => setError('کپی خودکار انجام نشد؛ کلید را از کادر کپی کنید.'));
          }}>کپی کلید</button>
        </div>}
        {deleting === key.id && <div role="group" aria-label="تأیید حذف کلید">
          <p>کلید «{key.label}» از استودیو حذف شود؟{key.active ? ' این سرویس تا انتخاب کلید دیگری غیرفعال می‌شود.' : ''}</p>
          <button type="button" disabled={busy} onClick={() => void run('delete', key.id)}>بله، حذف شود</button>{' '}
          <button type="button" disabled={busy} onClick={() => setDeleting('')}>انصراف</button>
        </div>}
      </article>)}
      <form onSubmit={submit} className="provider-key-add">
        <h4>افزودن کلید {selected?.label}</h4>
        <div className="form-grid">
          <label>عنوان کلید<input value={label} maxLength={100} disabled={busy} onChange={event => setLabel(event.target.value)} placeholder="مثلاً حساب اصلی" /></label>
          <label>توکن یا کلید API<input type="password" dir="ltr" autoComplete="off" spellCheck={false} required minLength={10} maxLength={4096}
            value={token} disabled={busy} onChange={event => setToken(event.target.value)} /></label>
        </div>
        <label className="provider-key-check"><input type="checkbox" checked={activate} disabled={busy} onChange={event => setActivate(event.target.checked)} />این کلید فعال شود</label>
        <button type="submit" disabled={busy || !selected || !token.trim()}>{busy ? 'در حال انجام…' : 'ثبت کلید'}</button>
      </form>
      <p className="hint">نمایش و مدیریت کلیدها فقط برای مالک است. حذف از اینجا، کلید را در حساب سرویس‌دهنده باطل نمی‌کند.</p>
    </>}
  </section>;
}
