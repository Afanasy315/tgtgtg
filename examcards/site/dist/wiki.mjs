import {clean,card,addCards} from './core.mjs'

export async function lookup(input,status,signal){
  const queries=[...new Set(input.split('\n').map(clean).filter(Boolean))]
  if(!queries.length||queries.length>10||queries.some(q=>q.length>180))throw Error('Введите до 10 коротких тем или вопросов, каждый с новой строки.')
  const result={cards:[]}
  for(const [i,query] of queries.entries()){
    status('Ищу статью · '+(i+1)+' из '+queries.length)
    const term=query.replace(/^\d+[.)]\s*/,'').replace(/^(что такое|кто так(?:ой|ая)|расскажите про|понятие)\s+/iu,'').replace(/[?!.]+$/,'')
    const params=new URLSearchParams({action:'query',format:'json',formatversion:2,origin:'*',generator:'search',gsrsearch:term,gsrlimit:1,prop:'extracts',explaintext:1,exintro:1})
    let page
    try{
      const response=await fetch('https://ru.wikipedia.org/w/api.php?'+params,{signal,credentials:'omit',referrerPolicy:'no-referrer'})
      if(!response.ok)throw Error()
      const data=await response.json()
      if(data.error)throw Error()
      page=data.query?.pages?.[0]
    }catch{throw Error('Нет доступа к Википедии. Вставьте конспект в режиме «По материалам».')}
    if(!page?.extract||!Number.isSafeInteger(page.pageid)){
      addCards(result,[card(query,'','Нет статьи')])
      continue
    }
    const name=page.title,source='Википедия · '+page.pageid+' · CC BY-SA 4.0'
    const sentences=clean(page.extract.replace(/\u0301/g,'').replace(/\([^()]*\)/g,'')).split(/(?<=[.!?])\s+(?=[А-ЯA-Z])/u)
    const first=sentences[0]
    if(first.length<12||first.length>1100){addCards(result,[card(query,'',source,name)]);continue}
    addCards(result,[card('Что такое «'+name+'»?',first,source,name)])
    for(const s of sentences.slice(1,9)){
      if(s.length<35||s.length>350)continue
      const terms=[...s.matchAll(/(?<![\p{L}\d])(?:\d{3,4}|[\p{L}]{6,})(?![\p{L}\d])/gu)]
      const target=terms.find(t=>/^\d/.test(t[0]))||terms.filter(t=>!/^(котор|явля|происход|также|извест|перв|составля|назыв|представ)/iu.test(t[0])).sort((a,b)=>b[0].length-a[0].length)[0]
      if(target)addCards(result,[card(s.slice(0,target.index)+'____'+s.slice(target.index+target[0].length),target[0],source,name)])
    }
  }
  return result.cards
}
