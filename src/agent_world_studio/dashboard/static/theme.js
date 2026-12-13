const root=document.documentElement
function themePreference(value){
 try{
  if(value)localStorage.setItem("agws-theme",value)
  return localStorage.getItem("agws-theme")
 }catch(error){
  if(error.name!=="SecurityError"&&error.name!=="QuotaExceededError")throw error
  // The switch still works for this page when browser storage is disabled.
  return null
 }
}
root.dataset.theme=themePreference()||(matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light")
