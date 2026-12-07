'use client';

import {FormEvent, useCallback, useEffect, useState} from 'react';
import {explain, get, post, remove} from './api-client';
import styles from './m3-cloud.module.css';

export const profileEndpoint = '/m3/cloud-profiles';
export type CloudProfile = {id:string;name:string;host:string;port:number;host_key_fingerprint:string|null;
  last_probe_json?:{status:string;os_id?:string;os_version?:string;python?:string;nvidia_driver?:string;boltz?:string;d2?:{status:string;verified_files:number}}};

export function CloudServerPanel({en}: {en:boolean}) {
  const t = (zh:string, eng:string) => en ? eng : zh;
  const [profiles, setProfiles] = useState<CloudProfile[]>([]);
  const [pins, setPins] = useState<Record<string,string>>({});
  const [busy, setBusy] = useState(false);
  const [auth, setAuth] = useState('PASSWORD');
  const [error, setError] = useState('');
  const refresh = useCallback(async () => setProfiles(await get<CloudProfile[]>(profileEndpoint)), []);
  useEffect(() => {void refresh().catch(err => setError(explain(err, en)));}, [refresh,en]);

  async function action(run:()=>Promise<unknown>) {
    setBusy(true); setError('');
    try {await run(); await refresh();}
    catch (err) {setError(explain(err,en));}
    finally {setBusy(false);}
  }

  function save(event:FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const raw = Object.fromEntries(new FormData(form));
    form.reset();
    void action(() => post(profileEndpoint, raw, crypto.randomUUID()));
  }

  return <section className={`panel ${styles.panel}`}>
    <h2>{t('云服务器','Cloud servers')}</h2>
    <form onSubmit={save}>
      <label>{t('名称','Name')}<input name="name" required maxLength={80}/></label>
      <label>{t('SSH 连接地址','SSH address')}<input name="address" placeholder="ssh -p 22 user@server.example" required/></label>
      <label>{t('凭据类型','Authentication')}<select name="auth_kind" value={auth} onChange={event=>setAuth(event.target.value)}><option value="PASSWORD">{t('密码','Password')}</option><option value="PRIVATE_KEY">{t('SSH 私钥','SSH private key')}</option></select></label>
      <label>{t('密码或私钥','Password or private key')}{auth==='PASSWORD'?<input name="credential" type="password" autoComplete="new-password" required maxLength={5300}/>:<textarea name="credential" rows={2} autoComplete="off" spellCheck={false} required maxLength={5300}/>}</label>
      <label>{t('远端工作目录','Remote work directory')}<input name="work_dir" placeholder="/srv/assign-work" required/></label>
      <label>{t('远端 Python 路径','Remote Python executable')}<input name="python_path" defaultValue="/usr/bin/python3" required/></label>
      <label>{t('D2 原件目录（选填）','D2 overlay directory (optional)')}<input name="d2_overlay_dir" placeholder="/srv/d2-overlay"/></label>
      <button disabled={busy}>{t('加密保存连接','Save encrypted connection')}</button>
    </form>
    {profiles.map(profile => <article key={profile.id} className="row"><div>
      <strong>{profile.name}</strong><small>{profile.host}:{profile.port}</small>
      <small>{profile.last_probe_json?.status || t('待验签或探测','Awaiting fingerprint or probe')}</small>
      {profile.last_probe_json?.d2 && <small>{profile.last_probe_json.d2.status} · {profile.last_probe_json.d2.verified_files}/9</small>}
      {pins[profile.id] && <p><code>{pins[profile.id]}</code></p>}
    </div><div className="actions">
      <button disabled={busy} onClick={() => {
        if(window.confirm(t('清除这台服务器保存在本机的凭据？历史方案会保留。','Clear this server’s local credential? Saved plans will be kept.')))
          void action(() => post(profileEndpoint+'/'+profile.id+'/clear-credential',{},crypto.randomUUID()));
      }}>{t('清除凭据','Clear credential')}</button>
      <button disabled={busy} onClick={() => {
        if(window.confirm(t('删除这台服务器及本机加密凭据？','Delete this server and its encrypted local credential?')))
          void action(() => remove(profileEndpoint+'/'+profile.id,crypto.randomUUID()));
      }}>{t('删除连接','Delete connection')}</button>
      {!profile.host_key_fingerprint && <button disabled={busy} onClick={() => void action(async () => {
        const key = await get<{fingerprint:string}>(profileEndpoint+'/'+profile.id+'/host-key');
        setPins(old=>({...old,[profile.id]:key.fingerprint}));
      })}>{t('查看主机指纹','View host fingerprint')}</button>}
      {!profile.host_key_fingerprint && pins[profile.id] && <button disabled={busy} onClick={() => {
        if(window.confirm(t('已与服务器控制台核对该指纹？','Does this fingerprint match the server console?')))
          void action(() => post(profileEndpoint+'/'+profile.id+'/trust',{fingerprint:pins[profile.id]},crypto.randomUUID()));
      }}>{t('确认并固定指纹','Confirm and pin fingerprint')}</button>}
      {profile.host_key_fingerprint && <>
        <button disabled={busy} onClick={() => void action(() => post(profileEndpoint+'/'+profile.id+'/probe',{},crypto.randomUUID()))}>{t('探测计算环境','Probe compute environment')}</button>
        <button disabled={busy} onClick={() => {
          if(window.confirm(t('清除已固定的主机指纹？','Clear the pinned host fingerprint?')))
            void action(() => post(profileEndpoint+'/'+profile.id+'/reset-trust',{},crypto.randomUUID()));
        }}>{t('重置指纹','Reset fingerprint')}</button>
        <button disabled={busy} onClick={() => {
          if(window.confirm(t('允许在已选云服务器安装指定版本 Boltz？','Install the pinned Boltz version on this cloud server?')))
            void action(() => post(profileEndpoint+'/'+profile.id+'/bootstrap',{confirmed:true},crypto.randomUUID()));
        }}>{t('安装指定 Boltz','Install pinned Boltz')}</button>
      </>}
    </div></article>)}
    {error && <p role="alert">{error}</p>}
  </section>;
}
