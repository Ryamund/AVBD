using System.Text.Json;

namespace Avbd;

internal sealed class FilmConfirmation : Form
{
    internal static readonly (string Label,string Key)[] Fields = [
        ("下载来源","origin"),("任务创建（北京时间）","created"),("下载完成（北京时间）","finished"),
        ("本地导入（北京时间）","imported"),("迅雷原生任务 ID","nativeId"),("Amane 刮削来源","scraped"),
        ("Emby 首次入库确认（北京时间）","indexed"),("原始路径","original")];
    static string V(JsonElement r,string k)=>FilmDeletionWindow.Value(r,k);
    internal static string Field(JsonElement p,string key)=>
        p.TryGetProperty("identity",out var identity) && V(identity,key) is { Length:>0 } value ? value : "无记录";
    internal static string PreferencePath=>Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"AVBD","film-poster-size.txt");
    internal static int LoadSize(string path){
        try {if(int.TryParse(File.ReadAllText(path),out int size))return Math.Clamp(size,100,320);}
        catch(IOException){} catch(UnauthorizedAccessException){}
        return 220;
    }
    internal static Bitmap? Original(string path){
        if(!Path.IsPathFullyQualified(path) || path.StartsWith(@"\\") || !File.Exists(path))return null;
        try {
            using var stream=new FileStream(path,FileMode.Open,FileAccess.Read,FileShare.ReadWrite|FileShare.Delete);
            using var decoded=Image.FromStream(stream);
            return new Bitmap(decoded);
        } catch(Exception e) when(e is IOException or UnauthorizedAccessException or ArgumentException or OutOfMemoryException or System.Runtime.InteropServices.ExternalException){return null;}
    }
    readonly Bitmap? original;
    readonly string preference;
    internal readonly PictureBox Picture=new(){BackColor=Color.Black,SizeMode=PictureBoxSizeMode.Zoom,Dock=DockStyle.Fill};
    internal readonly NumericUpDown Pixels=new(){Minimum=100,Maximum=320,Increment=10,Width=65};
    internal readonly Button ConfirmButton=new(){AutoSize=true,DialogResult=DialogResult.OK};
    internal readonly TableLayoutPanel Body=new(){Dock=DockStyle.Fill,RowCount=2,ColumnCount=2,Padding=new Padding(10)};
    internal readonly TextBox Identity=new(){ReadOnly=true,Multiline=true,ScrollBars=ScrollBars.Vertical,Dock=DockStyle.Fill};
    internal FilmConfirmation(JsonElement p,bool physical,string? preferencePath=null){
        preference=preferencePath??PreferencePath;
        Text=physical?"彻底删除影片":"仅移除任务记录";Size=new Size(1000,690);MinimumSize=new Size(710,550);StartPosition=FormStartPosition.CenterParent;
        Body.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute));Body.ColumnStyles.Add(new ColumnStyle(SizeType.Percent,100));
        Body.RowStyles.Add(new RowStyle(SizeType.Absolute));Body.RowStyles.Add(new RowStyle(SizeType.Percent,100));
        var art=new TableLayoutPanel{Dock=DockStyle.Fill,RowCount=2,ColumnCount=1,Margin=new Padding(0,0,10,0)};
        art.RowStyles.Add(new RowStyle(SizeType.Percent,100));art.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        var sizeBar=new FlowLayoutPanel{Dock=DockStyle.Fill,AutoSize=true,WrapContents=true};
        sizeBar.Controls.Add(new Label{Text="海报宽度 (px)",AutoSize=true,Anchor=AnchorStyles.Left});sizeBar.Controls.Add(Pixels);
        art.Controls.Add(Picture,0,0);art.Controls.Add(sizeBar,0,1);
        original=Original(V(p,"poster"));Picture.Image=original;
        if(original!=null){Picture.Cursor=Cursors.Hand;Picture.AccessibleName="打开原始海报";Picture.Click+=(_,_)=>{using var viewer=LargePoster(original);viewer.ShowDialog(this);};}
        var info=new List<string>{V(p,"name"),"影片编号　"+Field(p,"number")};
        info.AddRange(Fields.Select(f=>f.Label+"　"+Field(p,f.Key)));
        info.Add("Library 路径　"+V(p,"target"));Identity.Text=string.Join(Environment.NewLine,info);
        var lines=new List<string>{"Emby "+V(p,"item")+"　Amane "+V(p,"media"),"预计释放 "+(physical?$"{p.GetProperty("bytes").GetInt64()/1048576d:N1} MiB":"0 B"),"成员 "+V(p,"key")};
        foreach(var f in p.GetProperty("files").EnumerateArray())lines.Add($"{V(f,"role")}　{V(f,"path")}\r\n    NTFS {V(f,"fileId")}　链接数 {V(f,"links")}");
        foreach(var link in p.GetProperty("retained").EnumerateArray())lines.Add("保留的其他硬链接　"+link);
        foreach(var issue in p.GetProperty("issues").EnumerateArray())lines.Add("待核实　"+issue);
        var details=new TextBox{Multiline=true,ReadOnly=true,Dock=DockStyle.Fill,ScrollBars=ScrollBars.Both,WordWrap=false,Text=string.Join(Environment.NewLine,lines)};
        Body.Controls.Add(art,0,0);Body.Controls.Add(Identity,1,0);Body.Controls.Add(details,0,1);Body.SetColumnSpan(details,2);
        var footer=new FlowLayoutPanel{Dock=DockStyle.Bottom,AutoSize=true,FlowDirection=FlowDirection.RightToLeft};
        var cancel=new Button{Text="取消",DialogResult=DialogResult.Cancel,AutoSize=true};
        ConfirmButton.Text=physical?"确认彻底删除":"确认仅移除记录";ConfirmButton.Enabled=!physical || p.GetProperty("issues").GetArrayLength()==0;
        footer.Controls.AddRange([cancel,ConfirmButton]);
        var warning=new Label{AutoSize=true,Dock=DockStyle.Bottom,Padding=new Padding(10,4,6,4),Text=physical?"此操作删除清单中的本地文件，并清理对应 Emby 与 Amane 条目。保留迅雷任务历史。":"仅移除控制中心任务记录。保留文件、迅雷任务和媒体库条目。"};
        Controls.Add(Body);Controls.Add(warning);Controls.Add(footer);CancelButton=cancel;AcceptButton=cancel;
        Pixels.Value=LoadSize(preference);SetSize();
        Pixels.ValueChanged+=(_,_)=>{
            SetSize();
            try{Directory.CreateDirectory(Path.GetDirectoryName(preference)!);File.WriteAllText(preference,Pixels.Value.ToString("0"));}
            catch(IOException){sizeBar.AccessibleDescription="未能保存显示尺寸";}catch(UnauthorizedAccessException){sizeBar.AccessibleDescription="未能保存显示尺寸";}
        };
    }
    void SetSize(){
        int width=(int)Pixels.Value;
        Body.ColumnStyles[0].Width=width+10;
        Body.RowStyles[0].Height=Math.Max(266,width+40);
        Body.PerformLayout();
    }
    internal static Form LargePoster(Bitmap? original){
        var viewer=new Form{Text="原始海报",StartPosition=FormStartPosition.CenterParent,Size=new Size(940,740),KeyPreview=true};
        var pic=new PictureBox{Image=original,Dock=DockStyle.Fill,SizeMode=PictureBoxSizeMode.Zoom,BackColor=Color.Black};
        var close=new Button{Text="关闭大图",AutoSize=true,Dock=DockStyle.Bottom,DialogResult=DialogResult.Cancel};
        var canvas=new Panel{Dock=DockStyle.Fill,AutoScroll=true,BackColor=Color.Black};
        canvas.Controls.Add(pic);
        var zoom=new CheckBox{Text="原始尺寸（1:1）",Dock=DockStyle.Bottom,AutoSize=true};
        zoom.CheckedChanged+=(_,_)=>{
            pic.Dock=zoom.Checked?DockStyle.None:DockStyle.Fill;
            pic.SizeMode=zoom.Checked?PictureBoxSizeMode.Normal:PictureBoxSizeMode.Zoom;
            if(zoom.Checked && original!=null)pic.Size=original.Size;
        };
        viewer.Controls.Add(canvas);viewer.Controls.Add(zoom);viewer.Controls.Add(close);viewer.CancelButton=close;
        return viewer;
    }
    protected override void Dispose(bool disposing){if(disposing)original?.Dispose();base.Dispose(disposing);}
}
