export type AppId = string;
export const sessionsApi = {
  async exportMarkdown(name:string, content:string) {
    const href=URL.createObjectURL(new Blob([content],{type:"text/markdown"}));
    const link=document.createElement("a");link.href=href;link.download=name.endsWith(".md")?name:name+".md";link.click();
    setTimeout(()=>URL.revokeObjectURL(href),5000);
    return link.download;
  },
};
