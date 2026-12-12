/** A resolved browser request can still leave the element in its original viewport. */
export async function enterNativeFullscreen(target:HTMLElement,doc:Document,timeoutMs=250){
  if(!doc.fullscreenEnabled || typeof target.requestFullscreen!=='function')return false;
  let timer:ReturnType<typeof setTimeout>|undefined;
  try{
    await Promise.race([target.requestFullscreen(),new Promise<void>(resolve=>{timer=setTimeout(resolve,timeoutMs);})]);
  }catch{/* The calling viewer can still expand inside the viewport. */}
  finally{clearTimeout(timer);}
  return doc.fullscreenElement===target;
}
