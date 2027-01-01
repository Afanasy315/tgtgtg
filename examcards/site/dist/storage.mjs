import {initial,validState} from './core.mjs'

const KEY='mnemo-v1'
export const config={}
let version=0,auth='',localCopy
export async function api(path,data,signal){
  const res=await fetch('/api/'+path,{method:data?'POST':'GET',headers:{'Content-Type':'application/json','X-Mnemo':'1',...(auth?{Authorization:auth}:{})},body:data?JSON.stringify(data):null,signal})
  const json=await res.json()
  if(!res.ok)throw Error(json.message||'Не удалось связаться с сервером.')
  return json
}
export async function load(){
  if(document.documentElement.hasAttribute('data-backend')){
    Object.assign(config,await api('config'))
    if(config.bot&&location.hash.includes('tgWebAppData=')){
      const sdk=document.createElement('script')
      sdk.src='https://telegram.org/js/telegram-web-app.js?65'
      try{
        await new Promise((resolve,reject)=>{sdk.onload=resolve;sdk.onerror=reject;document.head.append(sdk)})
        config.tg=window.Telegram.WebApp.initData
      }catch{}
      if(!config.tg)config.tg=new URLSearchParams(location.hash.slice(1)).get('tgWebAppData')
      if(!config.tg)throw Error('Заново откройте приложение через кнопку бота.')
      const login=await api('login',{data:config.tg})
      auth='Bearer '+login.token
    }else if(config.bot&&localStorage.getItem('mnemo-token')) auth='Bearer '+localStorage.getItem('mnemo-token')
    config.synced=!!auth
    if(config.synced)return sync()
    if(config.bot)config.ai=null
  }
  localCopy=localStorage.getItem(KEY)
  return localCopy ? JSON.parse(localCopy):initial()
}
export async function sync(){
  if(!config.synced){
    const raw=localStorage.getItem(KEY)
    if(raw&&raw!==localCopy){
      const data=JSON.parse(raw)
      if(validState(data)){localCopy=raw;return data}
    }
    return
  }
  const result=await api('state')
  if(version!==result.version){
    if(!validState(result.state))throw Error('Некорректные данные на сервере.')
    version=result.version;return result.state
  }
}
export async function save(state){
  if(!validState(state))throw Error('Не удалось сохранить. Проверьте размер карточек.')
  if(config.synced){
    const res=await api('state',{version,state})
    version=res.version
  }else{
    if(localCopy!==localStorage.getItem(KEY))throw Error('Данные изменились в другой вкладке. Обновите страницу.')
    const raw=JSON.stringify(state)
    try {localStorage.setItem(KEY,raw);localCopy=raw}
    catch{throw Error('Память браузера заполнена. Скачайте резервную копию в настройках.')}
  }
}
