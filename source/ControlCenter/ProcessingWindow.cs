using System.Text.Json;

namespace Avbd;

internal sealed class ProcessingWindow : Form
{
    private readonly IControl control;
    private readonly Action<string> open;
    private readonly Func<string,bool> confirmClassification;
    private readonly TabControl tabs = new() { Dock = DockStyle.Fill };
    private readonly Label counts = new() { Dock = DockStyle.Top, Height = 32, TextAlign = ContentAlignment.MiddleLeft };
    private readonly Label feedback = new() { AutoSize = true };
    private readonly ToolTip feedbackDetails=new();
    private readonly System.Windows.Forms.Timer timer = new() { Interval = 8000 };
    private readonly DataGridView[] grids = new DataGridView[6];
    private readonly ContextMenuStrip recoveryMenu=new();
    private readonly string[] names = ["影片任务", "已过滤文件", "待确认与异常文件","测试任务","历史与已取消","本地导入"];
    private readonly ToolStripDropDownButton manage=new("管理所选任务");
    private readonly TextBox filter=new(){Width=220,PlaceholderText="搜索名称、任务 ID、路径或状态"};
    private readonly Button selectAll=new(){Text="全选筛选结果",AutoSize=true};
    private readonly Button clearSelection=new(){Text="取消全选",AutoSize=true};
    private readonly string[] filters=new string[6];
    private static readonly (string Label,string Action)[] actions=[
        ("重新核验下载状态","check"),("重新确认主视频","register"),("重新刮削元数据","scrape"),
        ("重新整理入库","organize"),("重新检查 Emby","emby"),("打开原始下载目录","folder"),
        ("打开正式片库目录","library")];
    private readonly Button play = new() { Text = "打开影片", AutoSize = true };
    private readonly Button retry = new() { Text = "重试失败任务", AutoSize = true };
    private readonly Button main = new() { Text = "确认为正片", AutoSize = true };
    private readonly Button extra = new() { Text = "确认为附带视频", AutoSize = true };
    private readonly Button review = new() { Text = "保留待确认", AutoSize = true };
    private Task? activeRead;
    private readonly CancellationRefreshState cancellationState=new();
    private readonly Button cancelTask=new(){Text="取消归档",AutoSize=true};
    private bool changing, updating;

    internal ProcessingWindow(IControl control, Action<string> open, Func<string,bool>? confirmClassification=null)
    {
        this.control=control; this.open=open;
        this.confirmClassification=confirmClassification??(description=>MessageBox.Show(this,description,
            "确认影片归属",MessageBoxButtons.OKCancel,MessageBoxIcon.Question,MessageBoxDefaultButton.Button2)==DialogResult.OK);
        Text="处理任务"; Size=new Size(1140,500); StartPosition=FormStartPosition.CenterParent;
        for(int i=0;i<names.Length;i++)
        {
            var page=new TabPage(names[i]); var grid=new DataGridView { Dock=DockStyle.Fill, ReadOnly=true,
                AllowUserToAddRows=false, AllowUserToDeleteRows=false, RowHeadersVisible=false, MultiSelect=i!=4,
                SelectionMode=DataGridViewSelectionMode.FullRowSelect };
            var titles=i==0 ? new[]{"影片","下载器","处理阶段","完整性","元数据","Emby","字幕","最近活动","失败原因","Emby ID","下载任务 ID"} :
                i==4 ? new[]{"影片","下载器","状态","原任务 ID","归档时间"} :
                i==5 ? new[]{"文件","导入阶段","结果","原始路径","最近活动"} :
                i==3 ? new[]{"测试资源","原分组","下载器","处理阶段","元数据","任务 ID"} :
                new[]{"文件","所属任务","字节","时长（秒）","原因","判定依据","原始路径","下载原件","最近活动"};
            var keys=i==0 ? new[]{"name","provider","stage","integrity","meta","emby","subtitle","updated","reason","item","task"} :
                i==4 ? new[]{"name","provider","stage","task","updated"} :
                i==5 ? new[]{"name","stage","reason","source","updated"} :
                i==3 ? new[]{"name","testGroup","provider","stage","meta","task"} :
                new[]{"name","task","size","duration","reason","basis","source","kept","updated"};
            for (int c=0;c<keys.Length;c++) grid.Columns.Add(keys[c],titles[c]);
            grid.Columns[0].Width=185;
            if(i==1 || i==2)grid.Columns["source"]!.Width=300;
            if(i==0){
                grid.Columns.Insert(0,new DataGridViewImageColumn{Name="海报",Width=65,ImageLayout=DataGridViewImageCellLayout.Zoom});
                grid.RowTemplate.Height=74;
                grid.CellContentClick+=(_,e)=>{
                    if(e.ColumnIndex==0 && e.RowIndex>=0 && grid.Rows[e.RowIndex].Tag is JsonElement row)
                        FilmDeletionWindow.ShowPoster(this,Field(row,"deletePoster"));
                };
            }
            grids[i]=grid; page.Controls.Add(grid);tabs.TabPages.Add(page);
            grid.SelectionChanged+=(_,_)=>{if(!updating)Buttons();};
            if(i<4) AttachRecoveryMenu(grid);

        }
        var bar=new FlowLayoutPanel {Dock=DockStyle.Bottom,AutoSize=true};
        var reload=new Button {Text="刷新",AutoSize=true};
        var details=new Button {Text="任务详情",AutoSize=true};
        details.Click+=(_,_)=>{
            var row=Current();
            if(row.ValueKind!=JsonValueKind.Object)return;
            var info=new[]{"detail","reason","basis","source","task"}.Select(k=>Field(row,k)).Where(s=>s.Length>0).Distinct();
            MessageBox.Show(this,string.Join(Environment.NewLine,info),Field(row,"name"));
        };
        filter.TextChanged+=(_,_)=>{
            int page=tabs.SelectedIndex;
            if(page<0)return;
            filters[page]=filter.Text;
            FilmDeletionWindow.FilterRows(grids[page],row=>Matches(row,page));
            Buttons();
        };
        selectAll.Click+=(_,_)=>ChangeSelection(select:true);
        clearSelection.Click+=(_,_)=>ChangeSelection(select:false);
        bar.Controls.AddRange([reload,details,play,retry,cancelTask,main,extra,review,filter,selectAll,clearSelection,feedback]);
        var toolbar=new ToolStrip {Dock=DockStyle.Top,GripStyle=ToolStripGripStyle.Hidden};
        toolbar.Items.Add("导入本地视频",null,async (_,_)=>await Import(false));
        toolbar.Items.Add("导入本地文件夹",null,async (_,_)=>await Import(true));
        foreach(var (label,action) in actions)manage.DropDownItems.Add(label,null,async (_,_)=>await Recover(action));
        manage.DropDownOpening+=(_,_)=>EnableActions(manage.DropDownItems);
        toolbar.Items.Add(manage);
        toolbar.Items.Add("影片删除管理",null,(_,_)=>{using var d=new FilmDeletionWindow(control);d.ShowDialog(this);});
        Controls.Add(tabs); Controls.Add(counts); Controls.Add(toolbar); Controls.Add(bar);
        play.Click+=(_,_)=>{
            if(Selected() is [var row] && int.TryParse(Field(row,"item"),out int id) && id>0)
                this.open($"http://127.0.0.1:8096/web/index.html#!/item?id={id}");
        };
        retry.Click+=async (_,_)=>await Apply(null);
        cancelTask.Click+=async (_,_)=>await CancelSelectedTasks();
        main.Click+=async (_,_)=>await Apply("main"); extra.Click+=async (_,_)=>await Apply("extra");
        review.Click+=async (_,_)=>await Apply("review");
        reload.Click+=async (_,_)=>{if(!changing)await Read();};
        timer.Tick+=async (_,_)=>{if(!changing && !MenuOpen)await cancellationState.NormalCycleAsync(()=>Read(),()=>ReadLocalCancellations());};
        tabs.SelectedIndexChanged+=(_,_)=>{
            if(tabs.SelectedIndex<0)return;
            filter.Text=filters[tabs.SelectedIndex]??"";
            Buttons();
        };
        Buttons();
        Shown+=async (_,_)=>{timer.Start();await Read();};
        FormClosed+=(_,_)=>cancellationState.Dispose();
    }
    private static string Field(JsonElement r,string k)=>r.ValueKind==JsonValueKind.Object && r.TryGetProperty(k,out var v) ? v.ToString():"";
    private bool MenuOpen=>recoveryMenu.Visible || manage.DropDown.Visible;
    private JsonElement[] Selected()=>grids[tabs.SelectedIndex].SelectedRows.Cast<DataGridViewRow>()
        .Where(row=>row.Visible && row.Tag is JsonElement).OrderBy(row=>row.Index)
        .Select(row=>(JsonElement)row.Tag!).ToArray();

    private void ChangeSelection(bool select)
    {
        if(changing)return;
        var grid=grids[tabs.SelectedIndex];
        if(select && !grid.MultiSelect)return;
        updating=true;
        try{
            grid.ClearSelection();
            if(select)foreach(DataGridViewRow row in grid.Rows)if(row.Visible)row.Selected=true;
        }finally{updating=false;}
        Buttons();
    }

    private bool Matches(JsonElement row,int page)
    {
        string query=filters[page]?.Trim()??"";
        return query.Length==0 || new[]{"name","task","source","stage","reason","provider","meta","emby"}
            .Any(key=>Field(row,key).Contains(query,StringComparison.OrdinalIgnoreCase));
    }
    private async Task Import(bool folder)
    {
        if(changing)return;
        string[] paths;string number="";
        if(folder){
            using var dlg=new FolderBrowserDialog {Description="选择包含完整视频的文件夹（含子目录）",UseDescriptionForTitle=true};
            if(dlg.ShowDialog(this)!=DialogResult.OK)return;
            paths=[dlg.SelectedPath];
        }else{
            using var dlg=new OpenFileDialog {Title="选择完整本地视频",Multiselect=true,Filter="视频文件|*.mp4;*.mkv;*.avi;*.mov;*.m4v;*.webm;*.ts;*.m2ts;*.wmv"};
            if(dlg.ShowDialog(this)!=DialogResult.OK)return;
            paths=dlg.FileNames;
            if(paths.Length==1){
                using var prompt=new Form {Text="本地影片编号（可留空）",Width=450,Height=125,StartPosition=FormStartPosition.CenterParent};
                var box=new TextBox {Dock=DockStyle.Top,MaxLength=75,PlaceholderText="留空时使用原文件名"};
                var ok=new Button {Text="加入导入队列",DialogResult=DialogResult.OK,Dock=DockStyle.Bottom};
                prompt.Controls.Add(box);prompt.Controls.Add(ok);prompt.AcceptButton=ok;
                if(prompt.ShowDialog(this)!=DialogResult.OK)return;number=box.Text.Trim();
            }
        }
        changing=true;Buttons();
        try{
            var replies=new List<string>();
            foreach(var path in paths){
                var reply=await control.Run("import-local","-MediaPath",path,"-FilmNumber",number);
                if(IsDisposed)return;
                replies.Add(Path.GetFileName(path)+"　"+reply.Message);
            }
            tabs.SelectedIndex=5;await Read(true);
            if(!IsDisposed)MessageBox.Show(this,string.Join(Environment.NewLine,replies),"本地导入");
        }finally{changing=false;if(!IsDisposed)Buttons();}
    }
    private void EnableActions(ToolStripItemCollection items){
        int count=Selected().Length;
        foreach(ToolStripItem item in items){
            var a=actions.FirstOrDefault(pair=>pair.Label==item.Text).Action;
            if(a!=null)item.Enabled=!changing && count>0 && tabs.SelectedIndex<4 &&
                (count==1 || a is "check" or "scrape" or "organize" or "emby" or "archive" or "remove");
        }
    }
    private void AttachRecoveryMenu(DataGridView grid)
    {
        var menu=recoveryMenu;
        if(menu.Items.Count==0){
            foreach(var (label,mode) in new[]{("彻底删除影片","delete"),("仅移除任务记录","records")}){
                var command=menu.Items.Add(label,null,(_,_)=>{
                    if(tabs.SelectedIndex!=0 || Selected() is not [var item] ||
                        !item.TryGetProperty("deletePoster",out _) || !item.TryGetProperty("members",out var members))return;
                    var keys=members.EnumerateArray().Select(r=>Field(r,"key")).ToHashSet();
                    using var d=new FilmDeletionWindow(control,keys,mode);d.ShowDialog(this);
                });
                menu.Opening+=(_,_)=>command.Visible=tabs.SelectedIndex==0 && Selected() is [var item] && item.TryGetProperty("deletePoster",out _);
            }
            menu.Items.Add("导入本地视频",null,async (_,_)=>await Import(false));
            menu.Items.Add("导入本地文件夹",null,async (_,_)=>await Import(true));
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add("取消归档",null,async (_,_)=>await CancelSelectedTasks());
            foreach(var (label,action) in actions)menu.Items.Add(label,null,async (_,_)=>await Recover(action));
            menu.Opening+=(_,e)=>{e.Cancel=changing;EnableActions(menu.Items);};
        }
        grid.CellMouseDown+=(_,e)=>{
            if(e.Button!=MouseButtons.Right || e.RowIndex<0 || e.ColumnIndex<0)return;
            if(!grid.Rows[e.RowIndex].Selected){
                grid.ClearSelection();
                grid.CurrentCell=grid.Rows[e.RowIndex].Cells[e.ColumnIndex];
                grid.Rows[e.RowIndex].Selected=true;
            }
        };
        grid.CellMouseUp+=(_,e)=>{
            if(e.Button==MouseButtons.Right && e.RowIndex>=0 && e.ColumnIndex>=0)
                menu.Show(grid,grid.PointToClient(Cursor.Position));
        };
        grid.KeyDown+=(_,e)=>{
            if((e.KeyCode==Keys.Apps || (e.KeyCode==Keys.F10 && e.Shift)) && grid.CurrentCell is {} cell){
                var rect=grid.GetCellDisplayRectangle(cell.ColumnIndex,cell.RowIndex,true);
                menu.Show(grid,rect.Left,rect.Bottom);e.Handled=true;e.SuppressKeyPress=true;
            }
        };
    }

    private async Task Recover(string action)
    {
        if(changing)return;
        var selected=new List<JsonElement>();
        foreach(var data in Selected()){
            if(data.TryGetProperty("members",out var members))selected.AddRange(members.EnumerateArray());
            else selected.Add(data);
        }
        if(selected.Count==0)return;
        changing=true;Buttons();
        try{
            if((action is "register" or "folder" or "library") && selected.Count>1){
                using var pick=new Form {Text="选择要操作的来源文件",Width=640,Height=140,StartPosition=FormStartPosition.CenterParent};
                var list=new ComboBox {Dock=DockStyle.Top,DropDownStyle=ComboBoxStyle.DropDownList};
                foreach(var m in selected)list.Items.Add($"{Field(m,"name")}　{Field(m,"provider")}　{Field(m,"task")}");
                list.SelectedIndex=0;
                var ok=new Button {Text="确定",Dock=DockStyle.Bottom,DialogResult=DialogResult.OK};
                pick.Controls.Add(list);pick.Controls.Add(ok);pick.AcceptButton=ok;
                if(pick.ShowDialog(this)!=DialogResult.OK)return;
                selected=[selected[list.SelectedIndex]];
            }
            string path="",checksum="";
            if(action is "archive" or "remove"){
                var list=string.Join(Environment.NewLine,selected.Select(m=>$"{Field(m,"name")}　{Field(m,"task")}").Distinct());
                string question=action=="archive"?"确认以下下载任务已经取消，归入历史？":"从控制中心移除以下下载任务的处理记录？";
                if(MessageBox.Show(this,question+" 视频和硬链接均保留。"+Environment.NewLine+list,"确认任务管理",MessageBoxButtons.OKCancel)!=DialogResult.OK)return;
            }
            if(action=="register"){
                var current=selected[0];var h=Field(current,"hash");
                var provider=Field(current,"provider").Contains("迅雷")?"th":"local";
                var key=Field(current,"key");if(!key.StartsWith(h+"-",StringComparison.Ordinal))key=h;
                var location=await RunItem("recover-film","-Recovery","picker","-Provider",provider,"-TaskHash",h,"-TaskKey",key);
                if(!location.Success){MessageBox.Show(this,location.Message,"任务目录待核实");return;}
                using var parsedLocation=JsonDocument.Parse(location.Message);
                var directory=Field(parsedLocation.RootElement,"initialDirectory");
                var expected=Field(parsedLocation.RootElement,"expectedPath");
                if(!Directory.Exists(directory) && MessageBox.Show(this,"原下载目录不存在："+expected+Environment.NewLine+
                    "可返回后取消归档。确定则手动浏览选择视频。","原路径不存在",MessageBoxButtons.OKCancel,
                    MessageBoxIcon.Information,MessageBoxDefaultButton.Button2)!=DialogResult.OK)return;
                using var file=new OpenFileDialog {Title="重新确认当前任务主视频",InitialDirectory=directory,RestoreDirectory=true,
                    Filter="视频文件|*.mp4;*.mkv;*.avi;*.mov;*.m4v;*.webm;*.ts;*.m2ts;*.wmv"};
                if(file.ShowDialog(this)!=DialogResult.OK)return;
                path=file.FileName;
                feedback.Text="主片已确认，正在核实…";
                if(provider=="local"){
                    using var confirm=new Form {Text="本地完整性凭证（可选）",Width=620,Height=150,StartPosition=FormStartPosition.CenterParent};
                    var label=new Label {Text="优先复用原登记凭证；需要时填写发布方或独立完整原件的 SHA-256。",Dock=DockStyle.Top,Height=30};
                    var box=new TextBox {Dock=DockStyle.Top,MaxLength=64};
                    var ok=new Button {Text="开始核验",Dock=DockStyle.Bottom,DialogResult=DialogResult.OK};
                    confirm.Controls.Add(box);confirm.Controls.Add(label);confirm.Controls.Add(ok);confirm.AcceptButton=ok;
                    if(confirm.ShowDialog(this)!=DialogResult.OK)return;
                    checksum=box.Text.Trim();
                }
            }
            var results=new List<string>();
            var seen=new HashSet<(string,string,string)>();
            foreach(var m in selected){
                var h=Field(m,"hash");var key=Field(m,"key");var p=Field(m,"provider");
                if (!p.Contains("迅雷") && !p.Contains("本地")) continue;
                var provider=p.Contains("迅雷")?"th":"local";
                if(!key.StartsWith(h+"-",StringComparison.Ordinal))key=h;
                if(!seen.Add((provider,h,key)))continue;
                feedback.Text=$"正在核验 {Field(m,"name")}…";
                var reply=await RunItem("recover-film","-Recovery",action,"-Provider",provider,"-TaskHash",h,
                    "-TaskKey",key,"-LibraryId",Field(m,"item"),"-MediaPath",path,"-ExpectedHash",checksum);
                if(IsDisposed)return;
                if((action is "folder" or "library") && reply.Success){
                    if(Directory.Exists(reply.Message))System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo("explorer.exe"){ArgumentList={reply.Message},UseShellExecute=false});
                    else MessageBox.Show(this,"原始下载目录已移动。");
                    return;
                }
                results.Add($"{Field(m,"name")}（{Field(m,"task")}）　{(reply.Success?"":"失败：")}{reply.Message}");
            }
            await Read(true);
            if(!IsDisposed)MessageBox.Show(this,string.Join(Environment.NewLine,results),"手动恢复结果");
        }catch(Exception ex) when(ex is IOException or System.ComponentModel.Win32Exception){
            if(!IsDisposed)MessageBox.Show(this,ex.Message,"手动恢复");
        }finally{changing=false;if(!IsDisposed)Buttons();}
    }
    private JsonElement Current()=>tabs.SelectedIndex>=0 &&
        grids[tabs.SelectedIndex]?.CurrentRow is {Visible:true,Tag:JsonElement row}?row:default;

    private static bool CanClassify(JsonElement row)=>Field(row,"source")!="" &&
        System.Text.RegularExpressions.Regex.IsMatch(Field(row,"key"),"^[a-fA-F0-9]{40,64}-[0-9]+$");

    private void Buttons()
    {
        int page=tabs.SelectedIndex;
        if(page<0)return;
        var selected=Selected();
        manage.Enabled=!changing && page<4;
        selectAll.Visible=grids[page].MultiSelect;
        selectAll.Enabled=clearSelection.Enabled=!changing;
        play.Visible=retry.Visible=page==0;main.Visible=extra.Visible=review.Visible=page is 1 or 2;
        play.Enabled=selected is [var row] && Field(row,"item")!="";
        cancelTask.Enabled=!changing && TaskCancellationClient.SelectTargets(Selected().SelectMany(CancellationMembers)).Length>0;
        retry.Enabled=!changing && selected is [var retryRow] && Field(retryRow,"retryKey")!="";
        main.Enabled=extra.Enabled=review.Enabled=!changing && selected.Any(CanClassify);
    }

    private async Task<Reply> RunItem(string action,params string[] options)
    {
        try{return await control.Run(action,options);}
        catch(Exception ex) when(ex is IOException or System.ComponentModel.Win32Exception or InvalidOperationException){
            return new Reply(false,ex.Message,"");
        }
    }



    private static IEnumerable<JsonElement> CancellationMembers(JsonElement row)
    {
        if(row.TryGetProperty("members",out var members) && members.ValueKind==JsonValueKind.Array)
            return members.EnumerateArray().Select(m=>m.Clone());
        return [row];
    }

    private async Task CancelSelectedTasks()
    {
        if(changing)return;
        var selected=TaskCancellationClient.SelectTargets(Selected().SelectMany(CancellationMembers));
        if(selected.Length==0)return;
        if(MessageBox.Show(this,"确定取消所选 AVBD 处理任务吗？此操作只停止 AVBD 后续处理，不会暂停迅雷下载，也不会删除本地文件。已经提交给 Amane 的工作可能继续运行。",
            "取消所选任务",MessageBoxButtons.OKCancel,MessageBoxIcon.Question,MessageBoxDefaultButton.Button2)!=DialogResult.OK)return;
        changing=true;
        cancellationState.BeginCancellation();
        timer.Stop();
        Buttons();
        try
        {
            var results=new List<string>();
            foreach(var row in selected)
            {
                string key=Field(row,"key");
                var generation=TaskCancellationClient.Generation(row);
                var reply=await TaskCancellationClient.CancelAndReconcile(control,key,generation,Guid.NewGuid().ToString("N"),cancellationState.Token);
                if(IsDisposed || cancellationState.Closed)return;
                string message=reply.Message;
                cancellationState.Accept(key,generation,reply);
                if(reply.Success)
                {
                    try
                    {
                        using var parsed=JsonDocument.Parse(reply.Message);
                        var result=parsed.RootElement;
                        message=Field(result,"message");
                        ApplyLocalCancellation(key,result);
                    }
                    catch(JsonException){message="取消结果无法核验，请查询 AVBD 本地取消状态。";}
                }
                results.Add(Field(row,"name")+"　"+message);
            }
            feedback.Text=string.Join("；",results);
            MessageBox.Show(this,string.Join(Environment.NewLine,results),"取消任务结果");
        }
        finally
        {
            changing=false;
            cancellationState.EndCancellation();
            if(!IsDisposed){timer.Start();Buttons();}
        }
    }


    private void ApplyLocalCancellation(string key,JsonElement result)
    {
        UpdateLocalCancellationRows();
    }

    private void UpdateLocalCancellationRows()
    {
        foreach(var grid in grids)
        {
            foreach(DataGridViewRow displayed in grid.Rows)
            {
                if(displayed.Tag is not JsonElement tag)continue;
                var merged=cancellationState.Merge(tag);displayed.Tag=merged;
                if(grid.Columns.Contains("stage"))displayed.Cells["stage"].Value=Field(merged,"stage");
                if(grid.Columns.Contains("reason"))displayed.Cells["reason"].Value=Field(merged,"reason");
            }
        }
    }

    private async Task ReadLocalCancellations()
    {
        if(changing || IsDisposed || cancellationState.Closed)return;
        changing=true;
        try
        {
            await cancellationState.PollAsync(control);
            if(!IsDisposed && !cancellationState.Closed)UpdateLocalCancellationRows();
        }
        finally{changing=false;if(!IsDisposed)Buttons();}
    }

    private async Task Apply(string? decision)
    {
        if(changing || (decision==null?tabs.SelectedIndex!=0:tabs.SelectedIndex is not (1 or 2)))return;
        string field=decision==null?"retryKey":"key";
        var selected=Selected();
        if(decision==null && selected.Length!=1)return;
        var items=(decision==null?selected.Where(row=>Field(row,field)!=""):selected.Where(CanClassify))
            .DistinctBy(row=>Field(row,field)).ToArray();
        if(items.Length==0)return;
        changing=true;Buttons();
        try{
            if(decision=="main" && !confirmClassification($"将以下 {items.Length} 个文件作为正片重新核验并入库？下载原件将保留。"+
                Environment.NewLine+string.Join(Environment.NewLine,items.Select(row=>Field(row,"name")))))return;
            var results=new List<string>();
            int failed=0;
            foreach(var row in items){
                string key=Field(row,field);
                var reply=decision==null?await RunItem("retry-processing","-TaskKey",key):
                    await RunItem("classify-file","-TaskKey",key,"-Decision",decision);
                if(IsDisposed)return;
                if(!reply.Success)failed++;
                results.Add(Field(row,"name")+"　"+(reply.Success?"":"失败：")+reply.Message);
            }
            await Read(true);
            if(IsDisposed)return;
            feedback.Text=items.Length==1?results[0]:$"成功 {items.Length-failed} 项，失败 {failed} 项";
            feedback.AccessibleDescription=string.Join(Environment.NewLine,results);
            feedbackDetails.SetToolTip(feedback,feedback.AccessibleDescription);
        }finally{changing=false;if(!IsDisposed)Buttons();}
    }

    private async Task Read(bool afterOperation=false)
    {
        if(IsDisposed)return;
        if(activeRead is {IsCompleted:false} previous){
            if(!afterOperation)return;
            await previous;
            if(IsDisposed)return;
        }
        activeRead=RefreshRows(afterOperation);
        await activeRead;
    }

    private async Task RefreshRows(bool afterOperation)
    {
        long revision=cancellationState.Revision;
        try {
            var result=await control.Run("processing-tasks");
            if(IsDisposed || !cancellationState.CanApplyNormal(revision) || (!afterOperation && (MenuOpen || changing)))return;
            if(!result.Success){feedback.Text=result.Message;return;}
            using var parsed=JsonDocument.Parse(result.Message);
            var root=parsed.RootElement;
            cancellationState.ObserveNormal(new[]{"films","filtered","review","tests","history","imports"}.SelectMany(list=>root.GetProperty(list).EnumerateArray()));
            var films=root.GetProperty("films").EnumerateArray().Select(cancellationState.Merge).ToArray();
            int Count(string key)=>films.Count(r=>r.TryGetProperty(key,out var value)&&value.ValueKind==JsonValueKind.True);
            counts.Text=$"  影片 {films.Length}    已入库 {Count("indexed")}    正在处理 {Count("processing")}    失败 {Count("failed")}    等待字幕 {Count("waiting")}";
            updating=true;
            int i=0;
            foreach(string list in new[]{"films","filtered","review","tests","history","imports"})
            {
                var grid=grids[i];
                var columns=grid.Columns.Cast<DataGridViewColumn>().ToArray();
                FilmDeletionWindow.UpdateRows(grid,root.GetProperty(list).EnumerateArray().Select(cancellationState.Merge).ToArray(),
                    row=>columns.Select(c=>c.Name=="海报"?(object)FilmDeletionWindow.Poster(Field(row,"deletePoster")):Field(row,c.Name)).ToArray(),
                    "key",row=>Matches(row,i));
                tabs.TabPages[i].Text=$"{names[i]}（{grid.Rows.Count}）";i++;
            }
            feedback.Text=DateTime.Now.ToString("HH:mm:ss");Buttons();
        }catch(JsonException){feedback.Text="任务数据格式无效";}
        catch(Exception ex) when(ex is IOException or System.ComponentModel.Win32Exception or InvalidOperationException){feedback.Text=ex.Message;}
        finally{updating=false;}
    }
    protected override void Dispose(bool disposing){
        if(disposing){
            cancellationState.Dispose();
            timer.Dispose();recoveryMenu.Dispose();feedbackDetails.Dispose();
            foreach(DataGridViewRow row in grids[0].Rows)(row.Cells[0].Value as Image)?.Dispose();
        }
        base.Dispose(disposing);
    }
}
