import './vendor/jszip.min.js'

export async function office(zipLib, bytes) {
  const zip=await zipLib.loadAsync(bytes)
  const paths=Object.keys(zip.files).filter(p=>/^word\/document\.xml$|^ppt\/slides\/slide\d+\.xml$|^content\.xml$/.test(p))
    .sort((a,b)=>a.localeCompare(b,'en',{numeric:true}))
  const out=[]
  let left=25000000
  for (const path of paths) {
    const f=zip.file(path)
    if((left-=f._data.uncompressedSize)<0) throw Error('Документ слишком большой. Разделите его на части.')
    const xml=await f.async('string')
    const lines=xml.replace(/<\/(?:w|a|text):p>|<(?:w|a):br\s*\/>/g,'\n').replace(/<w:tab\s*\/>/g,'\t')
      .replace(/<[^>]{1,10000}>/g,'').replace(/&lt;/g,'<').replace(/&gt;/g,'>').replace(/&quot;/g,'"').replace(/&apos;/g,"'").replace(/&amp;/g,'&').trim()
    if(lines) out.push(lines)
  }
  return out.join('\n')
}

const textTypes=['txt','md','tsv','srt','vtt']
export const pictures=['png','jpeg','jpg','webp']
export const sound=['ogg','oga','mp3','m4a','wav','aac','opus','flac','mp4','webm']
export const extension = name => name.split('.').pop().toLowerCase()
export const accepted=[...textTypes,...pictures,'docx','pptx','pdf','odt']
export const transcript=t=>t.replace(/^WEBVTT.*$|^(\d\d:)?\d\d:\d\d[,.]\d+ --> .*$/gm,'').replace(/^\d+\s*$/gm,'')
export async function readFiles(files,status) {
  let ocr,chars=0
  const docs=[]
  async function recognize(img){
    if(!ocr){
      const {default:Tesseract}=await import('./vendor/tesseract.esm.min.js')
      const base=new URL('./vendor/',import.meta.url).href
      ocr=await Tesseract.createWorker('rus+eng',1,{
        workerPath:base+'worker.min.js',workerBlobURL:false,corePath:base+'tesseract-core-lstm.js',
        langPath:base,gzip:false,errorHandler:()=>{}
      })
    }
    return (await ocr.recognize(img)).data.text
  }
  try{
    for(const f of files) {
      status('Читаю '+f.name)
      const ext=extension(f.name)
      const add=(s,page='')=>{
        const text=s.trim()
        if((chars+=text.length)>500000) throw Error('Больше 500 000 знаков. Загрузите материалы частями.')
        if(text)docs.push({name:f.name+page,text,program:/программ[аы]|билет|вопросы к/i.test(f.name)})
      }
      const start=docs.length
      if(textTypes.includes(ext)){
        const bytes=await f.arrayBuffer()
        let t=new TextDecoder().decode(bytes)
        if(t.includes('�')) t=new TextDecoder('windows-1251').decode(bytes)
        add(['vtt','srt'].includes(ext)?transcript(t):t)
      }else if(['docx','pptx','odt'].includes(ext)){
        add(await office(globalThis.JSZip,await f.arrayBuffer()))
      }else if(pictures.includes(ext)){
        status('Распознаю текст на фото…')
        add(await recognize(f))
      }else if(ext==='pdf'){
        const pdf=await import('./vendor/pdf.min.mjs')
        pdf.GlobalWorkerOptions.workerSrc=new URL('./vendor/pdf.worker.min.mjs',import.meta.url).href
        const doc=await pdf.getDocument({data:await f.arrayBuffer(),isEvalSupported:false}).promise
        try{
          for(let i=1;i<=doc.numPages;i++) {
            status(f.name+' · страница '+i+' из '+doc.numPages)
            const page=await doc.getPage(i), content=await page.getTextContent()
            let text=content.items.map(s=>s.str+(s.hasEOL?'\n':' ')).join('')
            if(text.trim().length<10) {
              status('Распознаю скан · '+i+' из '+doc.numPages)
              const canvas=document.createElement('canvas'), normal=page.getViewport({scale:1})
              const viewport=page.getViewport({scale:Math.min(2.5,2200/Math.max(normal.width,normal.height))})
              canvas.width=viewport.width
              canvas.height=viewport.height
              await page.render({canvasContext:canvas.getContext('2d'),viewport}).promise
              text=await recognize(canvas)
              canvas.width=0
            }
            add(text,' · стр. '+i)
            page.cleanup()
          }
        } finally { await doc.destroy() }
      } else throw Error('Не удалось прочитать формат .'+ext+'. Загрузите текст, PDF, документ или фото.')
      if(start===docs.length)throw Error('В файле «'+f.name+'» не удалось найти текст. Попробуйте более чёткий скан или вставьте текст.')
    }
  }finally{await ocr?.terminate()}
  return docs
}
