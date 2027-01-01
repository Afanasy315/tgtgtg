import icons from './vendor/icons.mjs'
import {count,dateKey,kinds} from './core.mjs'
export const $=(selector,root=document)=>root.querySelector(selector)
export const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))
export const icon=(name,size=20)=>'<svg class="icon" aria-hidden="true" width="'+size+'" height="'+size+'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">'+icons[name]+'</svg>'
export const label=(n)=>count(n,'карточка','карточки','карточек')
export const subjCount=(n)=>count(n,'предмет','предмета','предметов')
export const dayCount=(n)=>count(n,'день','дня','дней')
export const dateLabel=d=>new Date(d+'T12:00:00').toLocaleDateString('ru',{day:'numeric',month:'long',...(d.slice(0,4)!==dateKey().slice(0,4)?{year:'numeric'}:{})})
export const symbol={math:'radical',bio:'dna',history:'landmark',physics:'atom',language:'languages',other:'book-open'}
export const tile=(kind,n=26)=>'<span class="symbol '+kind+'">'+icon(symbol[kind],n)+'</span>'
export const btn=(action,ic,title,css='plain',txt='',extra='')=>'<button type="button" data-do="'+action+'" class="'+css+'" '+(title?'aria-label="'+esc(title)+'" title="'+esc(title)+'" ':'')+extra+'>'+(ic?icon(ic):'')+txt+'</button>'
export const addButton=()=>btn('add','plus','Добавить материал','primary add','Добавить материал')
export const closeButton=()=>btn('close','x','Закрыть','iconbtn')
export const heading=s=>'<div class="row"><h2 id="dialog-title">'+s+'</h2>'+closeButton()+'</div>'
export const empty=(ic,title,hint,button='')=>'<div class="blank"><span>'+icon(ic,30)+'</span><h3>'+esc(title)+'</h3><p>'+esc(hint)+'</p>'+button+'</div>'
export function notify(message) {
  const toast=$('#notice')
  toast.hidden=false
  toast.textContent=message
  clearTimeout(notify.timer)
  notify.timer=setTimeout(()=>toast.hidden=true,4200)
}
export function subjectFields(d) {
  return '<label>Название предмета<input name="name" maxlength="80" required placeholder="Например, биохимия" value="'+esc(d?.name)+'"></label>'+
    '<fieldset><legend>Значок</legend><div class="kinds">'+kinds.map((k,i)=>'<label><input type="radio" name="kind" value="'+k+'" '+((d?.kind||'other')===k?'checked':'')+' aria-label="'+['Математика','Биология','История','Физика','Языки','Книга'][i]+'">'+tile(k,23)+'</label>').join('')+'</div></fieldset>'+
    '<label>Дата экзамена <span class="secondary">по желанию</span><input type="date" name="exam" value="'+esc(d?.exam)+'"></label>'
}
export const modal=$('#modal')
export function show(html,wide=false) {
  modal.className=wide?'wide':''
  modal.innerHTML=html
  modal.setAttribute('aria-labelledby','dialog-title')
  if(!modal.open)modal.showModal()
  modal.scrollTop=0
}
export function error(msg){
  const el=$('.error',modal)
  if(!el)return notify(msg)
  el.textContent=msg
  if(msg)el.scrollIntoView({block:'nearest'})
}
export function confirmAction(title, text, action, fn) {
  show(heading(title)+'<p>'+esc(text)+'</p><div class="row actions">'+btn('close','','','soft','Отмена')+btn('confirm','','','danger',action)+'</div>')
  $('[data-do="confirm"]',modal).onclick=()=>{ modal.close(); fn() }
}

export function sourceLink(source){
  const page=source.match(/^Википедия · (\d+) · CC BY-SA 4\.0$/)
  if(!page)return esc(source)
  return `<a target="_blank" rel="noopener noreferrer" href="https://ru.wikipedia.org/?curid=${page[1]}">Википедия, адаптация</a> · <a href="https://creativecommons.org/licenses/by-sa/4.0/" target="_blank" rel="noopener noreferrer">CC BY-SA 4.0</a>`
}
