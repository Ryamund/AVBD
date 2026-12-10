using System.Text.Json;

namespace Avbd;

internal sealed class FilmDeletionWindow : Form
{
    private readonly IControl control;
    private readonly Func<JsonElement, bool, bool> confirmBatch;
    private readonly DataGridView films = Grid();
    private readonly DataGridView issues = Grid();
    private readonly DataGridView pending = Grid();
    private readonly TextBox notice = new() { Dock=DockStyle.Fill, Height=48, Multiline=true,
        ReadOnly=true, ScrollBars=ScrollBars.Vertical, AccessibleName="操作状态与错误详情" };
    
    private readonly ListBox progressRows = new() { Dock=DockStyle.Fill, Height=90, IntegralHeight=false,
        Visible=false, HorizontalScrollbar=true, AccessibleName="逐项操作结果" };
    private bool busy;
    private bool loading;
    private bool updating;
    private readonly HashSet<string> checkedKeys=[];
    private readonly HashSet<string> checkedTransactions=[];
    private readonly TabControl tabs=new(){Dock=DockStyle.Fill};
    private readonly TextBox filter=new(){Dock=DockStyle.Fill, AccessibleName="搜索当前列表"};
    private readonly string[] filters=["","",""];
    private readonly Label selectedCount=new(){Dock=DockStyle.Fill,AutoEllipsis=true,TextAlign=ContentAlignment.MiddleLeft};
    private readonly ComboBox batches=new(){Dock=DockStyle.Fill,DropDownStyle=ComboBoxStyle.DropDownList,AccessibleName="已保存批次"};
    private string? runningBatch;

    private readonly HashSet<string> scope;
    private readonly string? requestedMode;

    internal static string Value(JsonElement r, string k) =>
        r.ValueKind==JsonValueKind.Object && r.TryGetProperty(k,out var v) ? v.ToString() : "";

    internal static Bitmap Poster(string path)
    {
        var bmp=new Bitmap(68,88);
        using var g=Graphics.FromImage(bmp);
        g.Clear(Color.Black);
        if(path.Length==0 || !Path.IsPathFullyQualified(path) || path.StartsWith(@"\\") || !File.Exists(path))return bmp;
        try {
            using var stream=new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite|FileShare.Delete);
            using var pic=Image.FromStream(stream);
            var scale=Math.Min(68f/pic.Width,88f/pic.Height);
            float w=pic.Width*scale,h=pic.Height*scale;
            g.DrawImage(pic,(68-w)/2,(88-h)/2,w,h);
        } catch(Exception e) when(e is IOException or UnauthorizedAccessException or ArgumentException or OutOfMemoryException or System.Runtime.InteropServices.ExternalException) { g.Clear(Color.Black); }
        return bmp;
    }

    private static DataGridView Grid()=>new(){Dock=DockStyle.Fill,ReadOnly=true,RowHeadersVisible=false,
        MultiSelect=false,SelectionMode=DataGridViewSelectionMode.FullRowSelect,AllowUserToAddRows=false,AllowUserToDeleteRows=false};
    private static void Columns(DataGridView g,params string[] columns)
    {
        foreach(var c in columns)g.Columns.Add(c,c);
    }
    private static void PictureColumn(DataGridView g)
    {
        g.Columns.Add(new DataGridViewImageColumn {Name="海报",Width=72,ImageLayout=DataGridViewImageCellLayout.Zoom});
        g.RowTemplate.Height=90;
    }
    internal FilmDeletionWindow(IControl control,HashSet<string>? selected=null,string? mode=null,
        Func<JsonElement,bool,bool>? confirmBatch=null)
    {
        this.control=control;scope=selected??[];requestedMode=mode;
        this.confirmBatch=confirmBatch??((batch,physical)=>{
            using var confirmation=new FilmBatchConfirmation(batch,physical);
            return confirmation.ShowDialog(this)==DialogResult.OK;
        });
        Text="影片删除管理";Size=new Size(1030,600);MinimumSize=new Size(800,600);
        AutoScaleMode=AutoScaleMode.Dpi;StartPosition=FormStartPosition.CenterParent;
        
        foreach(var (title,grid) in new[]{("已确认正片",films),("非正片与归属异常",issues),("待恢复事务",pending)}){
            var page=new TabPage(title);page.Controls.Add(grid);tabs.TabPages.Add(page);
        }
        tabs.SelectedIndex=0;
        films.ReadOnly=false;
        films.Columns.Add(new DataGridViewCheckBoxColumn{Name="选择",Width=45,ReadOnly=false,SortMode=DataGridViewColumnSortMode.NotSortable});
        PictureColumn(films);Columns(films,"影片","编号","下载来源","Emby","原件","片库","预计释放");
        foreach(DataGridViewColumn column in films.Columns)column.ReadOnly=column.Name!="选择";
        Columns(films,FilmConfirmation.Fields.Skip(1).Select(f=>f.Label).Append("Library 路径").ToArray());
        Columns(issues,"文件","原因");issues.Columns[1].AutoSizeMode=DataGridViewAutoSizeColumnMode.Fill;
        pending.ReadOnly=false;pending.MultiSelect=true;
        pending.Columns.Add(new DataGridViewCheckBoxColumn{Name="选择",Width=45,SortMode=DataGridViewColumnSortMode.NotSortable});
        PictureColumn(pending);Columns(pending,"影片","阶段","待处理事项");
        foreach(DataGridViewColumn column in pending.Columns)column.ReadOnly=column.Name!="选择";
        pending.CurrentCellDirtyStateChanged+=(_,_)=>{if(pending.IsCurrentCellDirty)pending.CommitEdit(DataGridViewDataErrorContexts.Commit);};
        pending.CellValueChanged+=(_,e)=>{
            if(updating || e.RowIndex<0 || e.ColumnIndex!=0 || pending.Rows[e.RowIndex].Tag is not JsonElement transaction)return;
            string id=Value(transaction,"id");
            if(Equals(pending.Rows[e.RowIndex].Cells[0].Value,true))checkedTransactions.Add(id);else checkedTransactions.Remove(id);
            UpdateSelectedCount();
        };
        pending.Columns[4].AutoSizeMode=DataGridViewAutoSizeColumnMode.Fill;
        foreach(DataGridViewColumn column in films.Columns)column.ReadOnly=column.Name!="选择";
        films.CurrentCellDirtyStateChanged+=(_,_)=>{if(films.IsCurrentCellDirty)films.CommitEdit(DataGridViewDataErrorContexts.Commit);};
        films.CellValueChanged+=(_,e)=>{
            if(updating || e.RowIndex<0 || e.ColumnIndex!=0 || films.Rows[e.RowIndex].Tag is not JsonElement film)return;
            string key=Value(film,"key");
            if(Equals(films.Rows[e.RowIndex].Cells[0].Value,true))checkedKeys.Add(key);else checkedKeys.Remove(key);
            UpdateSelectedCount();
        };
        var menu=new ContextMenuStrip();
        menu.Items.Add("彻底删除影片",null,async (_,_)=>await Preview("delete"));
        menu.Items.Add("仅移除任务记录",null,async (_,_)=>await Preview("records"));films.ContextMenuStrip=menu;
        menu.Items.Add("选择同源影片",null,async (_,_)=>{
            if(films.CurrentRow?.Tag is not JsonElement film)return;
            if(busy || loading)return;
            string hash=Value(film,"hash");
            busy=true;
            try{
                if(scope.Count>0){
                    var data=await Query("list");
                    foreach(var member in data.GetProperty("films").EnumerateArray())
                        if(Value(member,"hash")==hash)scope.Add(Value(member,"key"));
                    await LoadRows();
                }
                foreach(DataGridViewRow row in films.Rows)
                    if(row.Tag is JsonElement other && Value(other,"hash")==hash)row.Cells[0].Value=true;
            }catch(Exception error){notice.Text=error.Message;}finally{busy=false;}
        });
        films.CellMouseDown+=(_,e)=>{
            if(e.Button==MouseButtons.Right && e.RowIndex>=0){
                films.CurrentCell=films.Rows[e.RowIndex].Cells[1];
                films.Rows[e.RowIndex].Selected=true;
            }
        };
        foreach(var grid in new[]{films,pending}){
            grid.CellContentClick+=(_,e)=>{
                if(e.ColumnIndex==1 && e.RowIndex>=0 && grid.Rows[e.RowIndex].Tag is JsonElement row)
                    ShowPoster(this,Value(row,"poster"));
            };
            grid.SelectionChanged+=(_,_)=>{if(!updating)UpdateSelectedCount();};
        }
        var bar=new FlowLayoutPanel {Dock=DockStyle.Fill,AutoSize=true,AutoSizeMode=AutoSizeMode.GrowAndShrink,
            WrapContents=true,Margin=Padding.Empty};
        var remove=new Button {Text="彻底删除影片",AutoSize=true};var records=new Button{Text="仅移除任务记录",AutoSize=true};
        var retry=new Button {Text="继续恢复所选事务",AutoSize=true};var refresh=new Button {Text="刷新",AutoSize=true};
        remove.Click+=async (_,_)=>await Preview("delete");records.Click+=async (_,_)=>await Preview("records");
        retry.Click+=async (_,_)=>await ResumeSelected();
        refresh.Click+=async (_,_)=>{if(!busy)await LoadRows();};
        var all=new Button{Text="全选筛选结果",AutoSize=true};
        var none=new Button{Text="取消全选",AutoSize=true};
        all.Click+=(_,_)=>ChangeSelection(select:true);
        none.Click+=(_,_)=>ChangeSelection(select:false);
        filter.TextChanged+=(_,_)=>{
            int page=tabs.SelectedIndex;
            if(page<0)return;
            filters[page]=filter.Text;
            FilterRows(ActiveGrid,row=>Matches(row,page));
            UpdateSelectedCount();
        };
        var details=new Button {Text="异常详情",AutoSize=true};
        details.Click+=(_,_)=>{
            if(issues.CurrentRow is {Visible:true,Tag:JsonElement row})
                MessageBox.Show(this,Value(row,"reason"),Value(row,"name"));
        };
        var pause=new Button{Text="暂停批次",AutoSize=true};
        pause.Click+=async (_,_)=>{if(runningBatch!=null)await Query("batch-pause",runningBatch);};
        var resumeBatch=new Button{Text="恢复所选批次",AutoSize=true};
        resumeBatch.Click+=async (_,_)=>{if(!busy && !loading && batches.SelectedItem is string id)await Execute("batch-resume",id);};
        foreach(var button in new[]{remove,records,retry,refresh,all,none,details,pause,resumeBatch})
            button.AutoSizeMode=AutoSizeMode.GrowAndShrink;
        // Keep variable-length text and the saved batch selector outside the action flow.
        // Native table rows reserve their own height; only the list consumes the remainder.
        bar.Controls.AddRange([remove,records,retry,refresh,all,none,details,pause]);
        var searchBar=new TableLayoutPanel {Dock=DockStyle.Fill,AutoSize=true,ColumnCount=2,RowCount=1,Margin=Padding.Empty};
        searchBar.RowStyles.Add(new RowStyle(SizeType.Absolute,filter.PreferredHeight+filter.Margin.Vertical));
        searchBar.ColumnStyles.Add(new ColumnStyle(SizeType.Percent,45));
        searchBar.ColumnStyles.Add(new ColumnStyle(SizeType.Percent,55));
        searchBar.Controls.Add(filter,0,0);searchBar.Controls.Add(selectedCount,1,0);
        selectedCount.Height=filter.PreferredHeight;
        selectedCount.TextChanged+=(_,_)=>selectedCount.AccessibleDescription=selectedCount.Text;
        var batchBar=new TableLayoutPanel {Dock=DockStyle.Fill,AutoSize=true,ColumnCount=2,RowCount=1,Margin=Padding.Empty};
        batchBar.ColumnStyles.Add(new ColumnStyle(SizeType.Percent,100));
        batchBar.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        batchBar.Controls.Add(batches,0,0);batchBar.Controls.Add(resumeBatch,1,0);
        var layout=new TableLayoutPanel {Dock=DockStyle.Fill,ColumnCount=1,RowCount=6,Padding=new Padding(6)};
        layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent,100));
        foreach(var kind in new[]{SizeType.AutoSize,SizeType.AutoSize,SizeType.AutoSize,
            SizeType.Percent,SizeType.AutoSize,SizeType.AutoSize})
            layout.RowStyles.Add(new RowStyle(kind,kind==SizeType.Percent?100:0));
        layout.Controls.Add(bar,0,0);layout.Controls.Add(searchBar,0,1);layout.Controls.Add(batchBar,0,2);
        layout.Controls.Add(tabs,0,3);layout.Controls.Add(progressRows,0,4);layout.Controls.Add(notice,0,5);
        // A fixed logical result height must not consume the whole list on a small/high-DPI window.
        void LimitProgressHeight()=>progressRows.MaximumSize=new Size(0,Math.Max(progressRows.Font.Height*2+8,ClientSize.Height/6));
        layout.Layout+=(_,_)=>{
            // A fill-docked count label must not feed its previous row height back into AutoSize.
            float height=filter.PreferredHeight+filter.Margin.Vertical;
            if(searchBar.RowStyles[0].Height!=height)searchBar.RowStyles[0].Height=height;
        };
        ClientSizeChanged+=(_,_)=>LimitProgressHeight();
        FontChanged+=(_,_)=>LimitProgressHeight();
        LimitProgressHeight();
        void UpdateTab(){
            int page=tabs.SelectedIndex;
            if(page<0)return;
            remove.Visible=records.Visible=page==0;
            retry.Visible=page==2;
            all.Visible=none.Visible=selectedCount.Visible=page!=1;
            details.Visible=page==1;
            batchBar.Visible=page==2;
            pause.Visible=page!=1;
            filter.PlaceholderText=page switch {0=>"搜索标题、编号或来源",1=>"搜索文件名或原因",_=>"搜索影片、事务 ID、阶段或原因"};
            filter.Text=filters[page];
            UpdateSelectedCount();
        }
        tabs.SelectedIndexChanged+=(_,_)=>UpdateTab();
        Controls.Add(layout);
        UpdateTab();
        Shown+=async (_,_)=>{await LoadRows();if(requestedMode!=null && films.Rows.Count==1)await Preview(requestedMode);};
    }
    private async Task<JsonElement> Query(string action,string key="")
    {
        var r=await control.Run("film-deletion","-Deletion",action,"-TaskKey",key);
        if(!r.Success)throw new InvalidOperationException(r.Message);
        using var doc=JsonDocument.Parse(r.Message);
        return doc.RootElement.Clone();
    }
    internal static void ShowPoster(IWin32Window parent,string path)
    {
        using var image=FilmConfirmation.Original(path);
        if(image==null)return;
        using var viewer=FilmConfirmation.LargePoster(image);
        viewer.ShowDialog(parent);
    }
    private async Task<string?> LoadRows()
    {
        if(loading)return null;
        loading=true;
        try{
            var data=await Query("list");if(IsDisposed)return null;
            updating=true;
            var filmData=data.GetProperty("films").EnumerateArray().Where(r=>scope.Count==0 || scope.Contains(Value(r,"key"))).ToArray();
            UpdateRows(films,filmData,r=>{
                var cells=new List<object>{checkedKeys.Contains(Value(r,"key")),Poster(Value(r,"poster")),Value(r,"name"),FilmConfirmation.Field(r,"number"),FilmConfirmation.Field(r,"origin"),Value(r,"embyStatus"),Value(r,"sourceStatus"),Value(r,"libraryStatus"),Space(r)};
                cells.AddRange(FilmConfirmation.Fields.Skip(1).Select(f=>FilmConfirmation.Field(r,f.Key)));
                cells.Add(Value(r,"target"));return cells.ToArray();
            },"key",r=>Matches(r,0));
            checkedKeys.IntersectWith(filmData.Select(r=>Value(r,"key")));
            UpdateRows(issues,data.GetProperty("issues").EnumerateArray().ToArray(),
                r=>[Value(r,"name"),Value(r,"reason")],IssueId,r=>Matches(r,1));
            var pendingData=data.GetProperty("pending").EnumerateArray().ToArray();
            UpdateRows(pending,pendingData,
                r=>[checkedTransactions.Contains(Value(r,"id")),Poster(Value(r,"poster")),Value(r,"name"),Value(r,"phase"),Value(r,"reason")],"id",r=>Matches(r,2));
            checkedTransactions.IntersectWith(pendingData.Select(r=>Value(r,"id")));
            var selectedBatch=batches.SelectedItem as string;
            batches.Items.Clear();
            foreach(var b in data.GetProperty("batches").EnumerateArray())batches.Items.Add(Value(b,"id"));
            if(selectedBatch!=null && batches.Items.Contains(selectedBatch))batches.SelectedItem=selectedBatch;
            else if(batches.Items.Count>0)batches.SelectedIndex=0;
            UpdateSelectedCount();
            notice.Text=$"可选择 {films.Rows.Count} 部正片";
            return null;
        }catch(Exception e){
            notice.Text="列表刷新失败："+e.Message;
            return notice.Text;
        }finally{updating=loading=false;}
    }

    private static (string Key,string Asset) IssueId(JsonElement row)
    {
        const string assetPrefix="文件归属待核验：";
        string reason=Value(row,"reason");
        return (Value(row,"key"),reason.StartsWith(assetPrefix,StringComparison.Ordinal)
            ? reason[assetPrefix.Length..] : Value(row,"name"));
    }
    private DataGridView ActiveGrid=>tabs.SelectedIndex switch {1=>issues,2=>pending,_=>films};
    private HashSet<string> ActiveChecks=>tabs.SelectedIndex==2?checkedTransactions:checkedKeys;

    private void ChangeSelection(bool select)
    {
        if(busy || loading || ActiveGrid==issues)return;
        var grid=ActiveGrid;
        updating=true;
        try{
            foreach(DataGridViewRow row in grid.Rows)
                if(!select || row.Visible)row.Cells[0].Value=select;
            if(select){
                string key=grid==pending?"id":"key";
                foreach(DataGridViewRow row in grid.Rows)
                    if(row.Visible && row.Tag is JsonElement item)ActiveChecks.Add(Value(item,key));
            }else{
                ActiveChecks.Clear();
                grid.ClearSelection();
            }
        }finally{updating=false;}
        UpdateSelectedCount();
    }

    private static string[] Targets(DataGridView grid,HashSet<string> checks,string key)
    {
        var rows=checks.Count==0?grid.SelectedRows.Cast<DataGridViewRow>():grid.Rows.Cast<DataGridViewRow>();
        return rows.Where(row=>row.Visible && row.Tag is JsonElement)
            .OrderBy(row=>row.Index).Select(row=>Value((JsonElement)row.Tag!,key))
            .Where(id=>checks.Count==0 || checks.Contains(id)).ToArray();
    }

    private void UpdateSelectedCount()
    {
        if(ActiveGrid==issues)return;
        var checks=ActiveChecks;
        int visible=Targets(ActiveGrid,checks,tabs.SelectedIndex==2?"id":"key").Length;
        selectedCount.Text=checks.Count==0?$"选中 {visible} 项，可勾选多项":
            $"勾选 {checks.Count} 项，本次可见 {visible} 项（仅操作可见勾选项）";
    }

    private bool Matches(JsonElement row,int page)
    {
        string query=filters[page].Trim();
        if(query.Length==0)return true;
        string text=page switch {
            0=>string.Join(" ",Value(row,"name"),FilmConfirmation.Field(row,"number"),FilmConfirmation.Field(row,"origin")),
            1=>string.Join(" ",Value(row,"name"),Value(row,"reason")),
            _=>string.Join(" ",Value(row,"name"),Value(row,"id"),Value(row,"phase"),Value(row,"reason"))
        };
        return text.Contains(query,StringComparison.OrdinalIgnoreCase);
    }

    internal static void FilterRows(DataGridView grid,Func<JsonElement,bool> matches)
    {
        if(grid.CurrentRow?.Tag is JsonElement current && !matches(current))grid.CurrentCell=null;
        foreach(DataGridViewRow row in grid.Rows){
            if(row.Tag is not JsonElement item)continue;
            bool visible=matches(item);
            if(!visible && row.Selected)row.Selected=false;
            row.Visible=visible;
        }
    }
    internal static void UpdateRows(DataGridView grid,JsonElement[] data,Func<JsonElement,object[]> cells,
        string key,Func<JsonElement,bool>? matches=null)=>UpdateRows(grid,data,cells,r=>Value(r,key),matches);

    internal static void UpdateRows<TKey>(DataGridView grid,JsonElement[] data,Func<JsonElement,object[]> cells,
        Func<JsonElement,TKey> id,Func<JsonElement,bool>? matches=null) where TKey:notnull
    {
        var oldRows=grid.Rows.Cast<DataGridViewRow>().ToArray();
        var previous=oldRows.Where(r=>r.Visible && r.Tag is JsonElement).ToArray();
        int focusIndex=Array.IndexOf(previous,grid.CurrentRow);
        int firstDisplayed=grid.FirstDisplayedScrollingRowIndex;
        int topIndex=Array.FindIndex(previous,row=>row.Index==firstDisplayed);
        var oldIds=previous.Select(row=>id((JsonElement)row.Tag!)).ToArray();
        var selection=previous.Where(row=>row.Selected).Select(row=>id((JsonElement)row.Tag!)).ToHashSet();
        int horizontal=grid.HorizontalScrollingOffset;
        int column=grid.CurrentCell?.ColumnIndex??0;
        var sort=grid.SortedColumn;
        var order=grid.SortOrder;
        var incoming=data.DistinctBy(id).ToArray();
        var positions=incoming.Select((row,index)=>(id:id(row),index)).ToDictionary(p=>p.id,p=>p.index);
        var rows=new Dictionary<TKey,DataGridViewRow>();
        foreach(var row in oldRows){
            if(row.Tag is JsonElement old && positions.ContainsKey(id(old)) && rows.TryAdd(id(old),row))continue;
            foreach(DataGridViewCell cell in row.Cells)if(cell.Value is Image image)image.Dispose();
            grid.Rows.Remove(row);
        }
        foreach(var item in incoming){
            var key=id(item);
            var values=cells(item);
            if(!rows.TryGetValue(key,out var row)){
                row=grid.Rows[grid.Rows.Add(values)];
                rows.Add(key,row);
            }else{
                foreach(DataGridViewCell cell in row.Cells)if(cell.Value is Image image)image.Dispose();
                row.SetValues(values);
            }
            row.Tag=item.Clone();
        }
        if(sort!=null && order!=SortOrder.None){
            grid.Sort(sort,order==SortOrder.Ascending?System.ComponentModel.ListSortDirection.Ascending:System.ComponentModel.ListSortDirection.Descending);
        }else if(grid.Rows.Cast<DataGridViewRow>().Where((row,index)=>positions[id((JsonElement)row.Tag!)]!=index).Any()){
            grid.Sort(Comparer<DataGridViewRow>.Create((left,right)=>positions[id((JsonElement)left.Tag!)]
                .CompareTo(positions[id((JsonElement)right.Tag!)])));
        }
        if(matches!=null)FilterRows(grid,matches);

        var first=grid.Rows.Cast<DataGridViewRow>().FirstOrDefault(row=>row.Visible);
        DataGridViewRow? Near(int previousIndex)
        {
            for(int i=Math.Max(0,previousIndex);i<oldIds.Length;i++)
                if(rows.TryGetValue(oldIds[i],out var row) && row.Visible)return row;
            for(int i=previousIndex-1;i>=0;i--)
                if(rows.TryGetValue(oldIds[i],out var row) && row.Visible)return row;
            return first;
        }
        var focus=Near(focusIndex);
        grid.CurrentCell=focus?.Cells.Cast<DataGridViewCell>().FirstOrDefault(cell=>cell.Visible && cell.ColumnIndex==column)
            ?? focus?.Cells.Cast<DataGridViewCell>().FirstOrDefault(cell=>cell.Visible);
        if(oldRows.Length>0){
            grid.ClearSelection();
            foreach(var key in selection)
                if(rows.TryGetValue(key,out var row) && row.Visible)row.Selected=true;
        }
        if(Near(topIndex) is {} start)grid.FirstDisplayedScrollingRowIndex=start.Index;
        grid.HorizontalScrollingOffset=horizontal;
    }
    private static string Space(JsonElement r)=>$"{r.GetProperty("bytes").GetInt64()/1048576d:N1} MiB";
    private static string DescribeTransaction(JsonElement result)
    {
        var phase=Value(result,"phase");
        var detail=Value(result,phase=="COMPLETED"?"description":"error");
        var parts=new List<string>{phase};
        if(!string.IsNullOrEmpty(detail))parts.Add(detail);
        if(result.TryGetProperty("amaneDetails",out var items) && items.ValueKind==JsonValueKind.Array)
            foreach(var item in items.EnumerateArray())
                if(item.ValueKind==JsonValueKind.String && item.GetString() is {Length:>0} text)parts.Add(text);
        return string.Join("　",parts);
    }
    private async Task Preview(string mode)
    {
        if(busy || loading || tabs.SelectedIndex!=0)return;
        films.EndEdit();
        var keys=Targets(films,checkedKeys,"key");
        if(keys.Length==0)return;
        busy=true;
        try{
            var batch=await Query("batch-"+mode,string.Join(",",keys));if(IsDisposed)return;
            if(confirmBatch(batch,mode=="delete"))await Execute("batch-confirm",Value(batch,"id"));
        }catch(Exception e){notice.Text=e.Message;}finally{busy=false;}
    }
    private async Task ResumeSelected()
    {
        if(busy || loading || tabs.SelectedIndex!=2)return;
        pending.EndEdit();
        var ids=Targets(pending,checkedTransactions,"id");
        if(ids.Length==0)return;
        busy=true;
        int completed=0,failed=0;
        progressRows.Items.Clear();progressRows.Visible=true;
        try{
            foreach(string id in ids){
                if(IsDisposed)break;
                notice.Text=$"正在恢复 {completed+failed+1}/{ids.Length} 笔事务…";
                try{
                    var result=await Query("resume",id);
                    bool success=Value(result,"phase")=="COMPLETED";
                    if(success)completed++;else failed++;
                    if(!IsDisposed)progressRows.Items.Add(id+"　"+DescribeTransaction(result));
                }catch(Exception error){
                    failed++;
                    if(!IsDisposed)progressRows.Items.Add(id+"　失败："+error.Message);
                }
            }
        }finally{
            if(!IsDisposed){
                var refreshError=await LoadRows();
                if(!IsDisposed)notice.Text=$"恢复结束：完成 {completed} 笔，未完成 {failed} 笔。"+refreshError;
            }
            busy=false;
        }
    }
    private async Task Execute(string op,string id)
    {
        busy=true;
        string? outcome=null;
        try{
            void ShowProgress(JsonElement data){
                if(IsDisposed)return;
                progressRows.Items.Clear();
                foreach(var step in data.GetProperty("steps").EnumerateArray())progressRows.Items.Add(step.ToString());
                progressRows.Visible=true;
            }
            bool batch=op.StartsWith("batch-");
            runningBatch=batch?id:null;
            notice.Text="正在读取事务进度…";
            var execution=Query(op,id);
            while(await Task.WhenAny(execution,Task.Delay(700))!=execution && !IsDisposed){
                try{
                    var progress=await Query(batch?"batch-status":"status",id);
                    if(batch){
                        progressRows.Items.Clear();progressRows.Visible=true;
                        foreach(var child in progress.GetProperty("transactions").EnumerateArray())
                            progressRows.Items.Add(Value(child.GetProperty("plan"),"name")+"　"+DescribeTransaction(child));
                        continue;
                    }
                    ShowProgress(progress);
                    if(!IsDisposed)notice.Text=Value(progress,"description")+"　已完成 "+progress.GetProperty("done").GetArrayLength()+" 项";
                }catch(InvalidOperationException){ /* The transaction result remains authoritative. */ }
            }
            var t=await execution;if(IsDisposed)return;
            if(batch){
                progressRows.Items.Clear();progressRows.Visible=true;
                foreach(var child in t.GetProperty("transactions").EnumerateArray())
                    progressRows.Items.Add(Value(child.GetProperty("plan"),"name")+"　"+DescribeTransaction(child));
            }
            if(!batch)ShowProgress(await Query("status",id));
            if(Value(t,"phase")=="COMPLETED"){
                var description=Value(t,"description");
                outcome=batch?"批次已完成，逐项结果见操作区。"
                    :string.IsNullOrEmpty(description)?"操作已完成":description;
            }else outcome="尚未完成，可在待恢复事务中重试。"+Value(t,"error");
        }catch(Exception e){outcome=e.Message;}finally{
            if(!IsDisposed){
                var refreshError=await LoadRows();
                if(!IsDisposed)notice.Text=string.Join("　",new[]{outcome,refreshError}.Where(text=>!string.IsNullOrEmpty(text)));
            }
            busy=false;
            runningBatch=null;
        }
    }
    protected override void Dispose(bool disposing){if(disposing)foreach(var grid in new[]{films,pending})foreach(DataGridViewRow row in grid.Rows)foreach(DataGridViewCell cell in row.Cells)if(cell.Value is Image image)image.Dispose();base.Dispose(disposing);}
}


