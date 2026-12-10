using System.Text.Json;
namespace Avbd;

internal sealed class FilmBatchConfirmation : Form
{
    readonly List<FilmConfirmation> children=[];
    internal FilmBatchConfirmation(JsonElement batch,bool physical,string? preferencePath=null){
        Text=physical?"批量彻底删除影片":"批量仅移除任务记录";
        Size=new Size(1080,800);MinimumSize=new Size(800,650);StartPosition=FormStartPosition.CenterParent;
        var tabs=new TabControl{Dock=DockStyle.Fill};
        Controls.Add(tabs);
        var selected=batch.GetProperty("transactions").EnumerateArray().Select(t=>t.GetProperty("plan")).ToArray();
        bool safe=true;
        foreach(var p in selected){
            var page=new TabPage(FilmConfirmation.Field(p,"number")+" "+FilmDeletionWindow.Value(p,"name"));
            var form=new FilmConfirmation(p,physical,preferencePath){TopLevel=false,FormBorderStyle=FormBorderStyle.None,Dock=DockStyle.Fill};
            foreach(var panel in form.Controls.OfType<FlowLayoutPanel>())panel.Visible=false;
            tabs.TabPages.Add(page);children.Add(form);page.Controls.Add(form);form.Visible=true;
            safe &= !physical || p.GetProperty("issues").GetArrayLength()==0;
        }
        var groupPage=new TabPage("同源影片与保留成员");
        var members=new FlowLayoutPanel{Dock=DockStyle.Fill,AutoScroll=true,FlowDirection=FlowDirection.TopDown,WrapContents=false};
        var chosen=selected.Select(p=>FilmDeletionWindow.Value(p,"key")).ToHashSet();
        var seen=new HashSet<string>();
        foreach(var p in selected){
            foreach(var film in p.GetProperty("sharedMembers").EnumerateArray()){
                string key=FilmDeletionWindow.Value(film,"key");
                if(!seen.Add(key))continue;
                var row=new FlowLayoutPanel{AutoSize=true,WrapContents=false};
                var image=FilmDeletionWindow.Poster(FilmDeletionWindow.Value(film,"poster"));
                row.Controls.Add(new PictureBox{Image=image,Size=new Size(68,88),BackColor=Color.Black});
                string scope=chosen.Contains(key)?(physical?"本次删除　":"本次仅移除记录　"):"保留　";
                row.Controls.Add(new Label{AutoSize=true,MaximumSize=new Size(830,0),Text=scope+FilmDeletionWindow.Value(film,"number")+" "+FilmDeletionWindow.Value(film,"name")+Environment.NewLine+FilmDeletionWindow.Value(film,"source")});
                row.Disposed+=(_,_)=>image.Dispose();members.Controls.Add(row);
            }
        }
        if(seen.Count==0)members.Controls.Add(new Label{Text="没有其他可显示的同源影片",AutoSize=true});
        members.Controls.Add(new Label{Text="保留迅雷任务历史及未选择的影片。",AutoSize=true});
        groupPage.Controls.Add(members);tabs.TabPages.Add(groupPage);
        var footer=new FlowLayoutPanel{Dock=DockStyle.Bottom,AutoSize=true,FlowDirection=FlowDirection.RightToLeft};
        var cancel=new Button{Text="取消",AutoSize=true,DialogResult=DialogResult.Cancel};
        var confirm=new Button{Text=physical?$"确认彻底删除 {selected.Length} 部":$"确认仅移除 {selected.Length} 部记录",AutoSize=true,DialogResult=DialogResult.OK,Enabled=safe};
        footer.Controls.AddRange([cancel,confirm]);Controls.Add(footer);CancelButton=cancel;AcceptButton=cancel;
    }
    protected override void Dispose(bool disposing){if(disposing)foreach(var form in children)form.Dispose();base.Dispose(disposing);}
}
