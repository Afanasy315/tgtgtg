import {createHash,createHmac,randomBytes,timingSafeEqual} from 'node:crypto'
import {DatabaseSync} from 'node:sqlite'
import {initial,validState} from './site/dist/core.mjs'
import {Problem} from './ai.mjs'

const digest=s=>createHash('sha256').update(s).digest('hex')
export function telegramUser(raw,token,now=Date.now()){
  if(!token||typeof raw!=='string'||raw.length>16384)return null
  const data=new URLSearchParams(raw)
  const hash=data.get('hash')
  if(!/^[a-f0-9]{64}$/.test(hash)||new Set(data.keys()).size!==data.size)return null
  data.delete('hash');data.sort()
  const check=Array.from(data,([key,value])=>key+'='+value).join('\n')
  const key=createHmac('sha256','WebAppData').update(token).digest()
  const expected=createHmac('sha256',key).update(check).digest()
  if(!timingSafeEqual(expected,Buffer.from(hash,'hex')))return null
  const stamp=Number(data.get('auth_date'))*1000
  if(!Number.isSafeInteger(stamp)||now-stamp>3600000||stamp-now>60000)return null
  try{
    const user=JSON.parse(data.get('user'))
    if(Number.isSafeInteger(user.id)&&user.id>0)return String(user.id)
  }catch{}
  return null
}
export class Store{
  constructor(path){
    this.db=new DatabaseSync(path)
    this.db.exec(`PRAGMA journal_mode=WAL;
      CREATE TABLE IF NOT EXISTS books(user TEXT PRIMARY KEY, version INTEGER, data TEXT, current TEXT);
      CREATE TABLE IF NOT EXISTS sessions(hash TEXT PRIMARY KEY, user TEXT, expires INTEGER, kind TEXT);`)
  }
  read(user){
    const get=this.db.prepare('SELECT * FROM books WHERE user=?')
    let row=get.get(user)
    if(!row){
      this.db.prepare('INSERT OR IGNORE INTO books VALUES(?,1,?,NULL)').run(user,JSON.stringify(initial(false)))
      row=get.get(user)
    }
    return {version:row.version,state:JSON.parse(row.data),current:row.current}
  }
  write(user,{version,state}){
    if(!Number.isSafeInteger(version)||!validState(state))throw new Problem('Некорректная колода.')
    const data=JSON.stringify(state)
    if(Buffer.byteLength(data)>5000000)throw new Problem('Лимит данных 5 МБ. Экспортируйте часть карточек.')
    const r=this.db.prepare('UPDATE books SET version=version+1, data=? WHERE user=? AND version=?').run(data,user,version)
    if(!r.changes)throw new Problem('Карточки изменились в другом окне. Обновите страницу и повторите действие.',409)
    return {version:version+1}
  }
  select(user,id){
    this.db.prepare('UPDATE books SET current=? WHERE user=?').run(id,user)
  }
  issue(user,kind='session'){
    this.db.prepare('DELETE FROM sessions WHERE expires<=?').run(Date.now())
    const code=kind==='pair'?randomBytes(6).toString('hex'):randomBytes(32).toString('hex')
    if(kind==='pair')this.db.prepare("DELETE FROM sessions WHERE kind='pair' AND user=?").run(user)
    this.db.prepare('INSERT INTO sessions VALUES(?,?,?,?)').run(digest(code),user,Date.now()+(kind==='pair'?300000:30*86400000),kind)
    return code
  }
  lookup(token,kind='session'){
    if(!token||typeof token!=='string')return null
    const row=this.db.prepare('SELECT user FROM sessions WHERE hash=? AND expires>? AND kind=?').get(digest(token),Date.now(),kind)
    if(kind==='pair'&&row)this.revoke(token)
    return row?.user||null
  }
  revoke(token){this.db.prepare('DELETE FROM sessions WHERE hash=?').run(digest(token))}
}
