using System.Reflection;
using System.Text.Json;
using Avbd;

internal static class RecoverySelectionTest
{
    private const BindingFlags Members = BindingFlags.NonPublic | BindingFlags.Instance;

    internal static void Check(bool condition, string message)
    {
        if (!condition) throw new InvalidOperationException(message);
    }

    internal static T Field<T>(object window, string name) =>
        (T)window.GetType().GetField(name, Members)!.GetValue(window)!;

    internal static void Invoke(object window, string name, params object[] arguments)
    {
        var result = window.GetType().GetMethod(name, Members)!.Invoke(window, arguments);
        if (result is Task task) task.GetAwaiter().GetResult();
    }

    internal static string Id(DataGridViewRow row, string key = "key") =>
        FilmDeletionWindow.Value((JsonElement)row.Tag!, key);

    internal static string Top(DataGridView grid, string key = "key") =>
        Id(grid.Rows[grid.FirstDisplayedScrollingRowIndex], key);

    internal static void PrepareScroll(DataGridView grid)
    {
        grid.Dock = DockStyle.None;
        grid.Size = new Size(590, 365);
        _ = grid.Handle;
        Check(grid.FindForm()?.Visible != true, "grid stays under a hidden form");
    }

    internal static JsonElement Film(string key, string name, string poster = "", string? origin = null) =>
        JsonSerializer.SerializeToElement(new {
            key, name, poster, bytes = 0L, identity = new {
                number = "QA-" + key, origin = origin ?? "隔离来源", created = "2026-12-05 10:00:00",
                finished = "2026-12-05 10:01:00", imported = "无", nativeId = "123",
                scraped = "本地", indexed = "2026-12-05 10:03:00", original = "fixture"
            }, target = "fixture", files = Array.Empty<object>(), retained = Array.Empty<object>(),
            hosts = Array.Empty<object>(), sharedMembers = Array.Empty<object>(), issues = Array.Empty<object>()
        });

    internal static JsonElement Transaction(string id, string name, string poster = "") =>
        JsonSerializer.SerializeToElement(new { id, name, poster, phase = "PARTIAL_FAILURE", reason = "retry" });

    private static void Click(Form window, string label)
    {
        var button = Descendants(window).OfType<Button>()
            .Single(control => control.Text == label);
        // PerformClick declines if the owner is hidden. Invoke the same control event, with no desktop input.
        typeof(Control).GetMethod("OnClick", Members)!.Invoke(button, [EventArgs.Empty]);
    }

    private static IEnumerable<Control> Descendants(Control parent)
    {
        foreach (Control child in parent.Controls) {
            yield return child;
            foreach (var nested in Descendants(child)) yield return nested;
        }
    }

    private static void LayoutTree(Control parent)
    {
        parent.PerformLayout();
        foreach (Control child in parent.Controls) LayoutTree(child);
        parent.PerformLayout();
    }

    private static void LayoutBounds(bool stress)
    {
        var failures = new List<string>();
        void Record(bool condition, string message) { if (!condition) failures.Add(message); }
        var sizes = new[] { new Size(800, 600), new Size(1030, 600), new Size(1280, 720) };
        foreach (var scale in new[] { 1f, 1.25f, 1.5f, 2f })
        foreach (var size in sizes) {
            var fake = new Fake { Films = [Film("long", new string('长', 180))] };
            using var window = new FilmDeletionWindow(fake);
            // Exercise WinForms layout scaling without changing the desktop DPI or showing a window.
            using var scaledFont = new Font(window.Font.FontFamily, window.Font.Size * scale, window.Font.Style);
            window.AutoScaleMode = AutoScaleMode.None;
            window.Font = scaledFont;
            window.Scale(new SizeF(scale, scale));
            window.MinimumSize = Size.Empty;
            window.Size = size;
            _ = window.Handle;
            var tabs = Field<TabControl>(window, "tabs");
            _ = tabs.Handle; // Hidden native tab lifecycle is needed for SelectedIndexChanged.
            var progress = Field<ListBox>(window, "progressRows");
            progress.Visible = true;
            progress.Items.Add("fixture: " + string.Concat(Enumerable.Repeat(@"C:\isolated\long-path\", 80)));
            if (stress) {
                var notice = (Control)window.GetType().GetField("notice", Members)!.GetValue(window)!;
                notice.Text = "列表刷新失败：" + string.Concat(Enumerable.Repeat("长错误与路径 C:\\isolated\\path\\ ", 100));
                Field<Label>(window, "selectedCount").Text = "勾选 999999 项，本次可见 99999 项（仅操作可见勾选项）";
                Field<TextBox>(window, "filter").Text = new string('查', 160);
                Field<ComboBox>(window, "batches").Items.Add(new string('b', 300));
                Field<ComboBox>(window, "batches").SelectedIndex = 0;
            }
            for (int page = 0; page < 3; page++) {
                tabs.SelectedIndex = page;
                LayoutTree(window);
                string context = $"size={size.Width}x{size.Height}, scale={scale:P0}, page={page}, stress={stress}";
                Console.WriteLine("LAYOUT " + context + $" font={window.Font.SizeInPoints}pt, list={tabs.Bounds}, progress={progress.Bounds}");
                foreach (var node in Descendants(window).Where(c => c is TableLayoutPanel or FlowLayoutPanel or Button or TextBox or Label or ListBox))
                    Console.WriteLine($"BOUNDS {node.GetType().Name} {node.Text}: {node.Bounds}; parent={node.Parent!.GetType().Name}; font={node.Font.SizeInPoints}pt");
                Record(!window.Visible, "layout fixture stays hidden: " + context);
                var labels = page switch {
                    0 => new[] { "彻底删除影片", "仅移除任务记录", "刷新", "全选筛选结果", "取消全选", "暂停批次" },
                    1 => new[] { "刷新", "异常详情" },
                    _ => new[] { "继续恢复所选事务", "刷新", "全选筛选结果", "取消全选", "恢复所选批次", "暂停批次" }
                };
                var controls = Descendants(window).OfType<Button>().Where(b => labels.Contains(b.Text)).Cast<Control>()
                    .Append(Field<TextBox>(window, "filter")).Append(progress).Append(tabs).ToList();
                if (page == 2) controls.Add(Field<ComboBox>(window, "batches"));
                foreach (var control in controls) {
                    for (Control child = control; child.Parent != null; child = child.Parent) {
                        var parent = child.Parent;
                        Record(parent.ClientRectangle.Contains(child.Bounds),
                            $"clipped {control.Text}: child={child.Bounds}, parent={parent.GetType().Name}/{parent.ClientRectangle}; {context}");
                    }
                    Record(control.Width > 0 && control.Height > 0, "control has usable bounds: " + context);
                    if (control is Button button) {
                        var preferred = button.GetPreferredSize(Size.Empty);
                        Record(button.Width >= preferred.Width && button.Height >= preferred.Height,
                            $"button caption clipped: {button.Text}; actual={button.Size}, preferred={preferred}; {context}");
                    }
                }
                Record(tabs.Height >= Math.Ceiling(45 * scale), "list keeps usable height: " + context);
                Record(progress.HorizontalScrollbar, "long operation paths remain horizontally scrollable");
                var buttons = controls.OfType<Button>().ToArray();
                for (int a = 0; a < buttons.Length; a++)
                for (int b = a + 1; b < buttons.Length; b++) {
                    Rectangle BoundsInForm(Control control) {
                        var origin = Point.Empty;
                        for (Control? at = control; at != window; at = at!.Parent) origin.Offset(at!.Location);
                        return new Rectangle(origin, control.Size);
                    }
                    Record(!BoundsInForm(buttons[a]).IntersectsWith(BoundsInForm(buttons[b])),
                        $"buttons overlap: {buttons[a].Text}={BoundsInForm(buttons[a])}, {buttons[b].Text}={BoundsInForm(buttons[b])}; " + context);
                }
            }
        }
        Check(failures.Count == 0, string.Join(Environment.NewLine, failures));
    }
    internal sealed class Fake : IControl
    {
        internal JsonElement[] Films = [], Pending = [], Issues = [], Processing = [], Review = [];
        internal readonly List<(string Command, string Key)> Calls = [];
        internal Func<string, string, Reply>? Action;
        internal string? ListFailure;
        internal static Reply Ok(object value) => new(true, JsonSerializer.Serialize(value), "");

        public Task<Reply> Run(string action, params string[] options)
        {
            var (command, key) = action == "film-deletion" ? (options[1], options[3]) :
                (action, options.Length >= 2 ? options[1] : "");
            Calls.Add((command, key));
            return Task.FromResult(command switch {
                "list" => ListFailure==null?Ok(new { films = Films, issues = Issues, pending = Pending, batches = Array.Empty<object>() }):
                    new Reply(false,ListFailure,""),
                "processing-tasks" => Ok(new { films = Processing, filtered = Array.Empty<object>(),
                    review = Review, tests = Array.Empty<object>(), history = Array.Empty<object>(), imports = Array.Empty<object>() }),
                _ => Action?.Invoke(command, key) ?? new Reply(false, "Unexpected command " + command, "")
            });
        }
    }

    private static void FilteredSelection()
    {
        var fake = new Fake { Films = [Film("keep", "匹配"), Film("hidden", "不显示")] };
        using var window = new FilmDeletionWindow(fake);
        Invoke(window, "LoadRows");
        var grid = Field<DataGridView>(window, "films");
        grid.Rows[1].Cells[0].Value = true;
        Field<TextBox>(window, "filter").Text = "匹配";
        Click(window, "全选筛选结果");
        Invoke(window, "Preview", "delete");
        Check(fake.Calls.Last() == ("batch-delete", "keep"), "filter must limit the preview to the visible checked film");
        Check(Equals(grid.Rows[1].Cells[0].Value, true), "hidden checkbox selection is retained");
        Check(Field<Label>(window, "selectedCount").Text.Contains("本次可见 1"), "visible action count is stated");
        var tabs = Field<TabControl>(window, "tabs");
        _ = tabs.Handle;
        Check(!window.Visible, "tab handle exists without showing the form");
        var filter = Field<TextBox>(window, "filter");
        tabs.SelectedIndex = 2;
        Check(filter.Text == "", "pending starts with its own filter");
        filter.Text = "独立查询";
        tabs.SelectedIndex = 0;
        Check(filter.Text == "匹配", "reopening films restores its search");
        Click(window, "取消全选");
        int before = fake.Calls.Count;
        Invoke(window, "Preview", "delete");
        Check(before == fake.Calls.Count && grid.Rows.Cast<DataGridViewRow>().All(row => Equals(row.Cells[0].Value, false)),
            "clear removes hidden checks and native selection fallback");
    }

    private static void FilmSelection()
    {
        var fake = new Fake { Films = [Film("one", "One"), Film("two", "Two"), Film("three", "Three")] };
        using var window = new FilmDeletionWindow(fake);
        Invoke(window, "LoadRows");
        var grid = Field<DataGridView>(window, "films");
        grid.ClearSelection();
        grid.Rows[2].Selected = true;
        Invoke(window, "Preview", "records");
        Check(fake.Calls.Last() == ("batch-records", "three"), "single highlighted film is the fallback");
        grid.Rows[0].Cells[0].Value = true;
        grid.Rows[1].Cells[0].Value = true;
        Invoke(window, "Preview", "delete");
        Check(fake.Calls.Last() == ("batch-delete", "one,two"), "multiple checked films take precedence");
        grid.Rows[0].Cells[0].Value = false;
        Invoke(window, "Preview", "delete");
        Check(fake.Calls.Last() == ("batch-delete", "two"), "deselection removes exactly one film");
    }

    private static void PendingSelection(bool native)
    {
        var fake = new Fake { Pending = [Transaction("a", "匹配一"), Transaction("b", "匹配二"), Transaction("c", "另项")] };
        fake.Action = (command, _) => {
            Check(command == "resume", "pending action only resumes");
            return Fake.Ok(new { phase = "COMPLETED" });
        };
        using var window = new FilmDeletionWindow(fake, confirmBatch: (_, _) => throw new Exception("Unexpected confirmation"));
        var grid = Field<DataGridView>(window, "pending");
        Field<TabControl>(window, "tabs").SelectedIndex = 2;
        Invoke(window, "LoadRows");
        if (native) {
            grid.Rows[0].Selected = true;
            grid.Rows[1].Selected = true;
        } else {
            grid.Rows[2].Cells[0].Value = true;
            Field<TextBox>(window, "filter").Text = "匹配";
            Click(window, "全选筛选结果");
            Check(Equals(grid.Rows[2].Cells[0].Value, true) && !grid.Rows[2].Visible,
                "hidden transaction keeps its check without joining the batch");
        }
        Invoke(window, "ResumeSelected");
        Check(fake.Calls.Where(c => c.Command == "resume").Select(c => c.Key).SequenceEqual(new[] {"a", "b"}),
            "two specific pending IDs resumed");
        Click(window, "取消全选");
        int before = fake.Calls.Count;
        Invoke(window, "ResumeSelected");
        Check(before == fake.Calls.Count && grid.SelectedRows.Count == 0, "cancel clears both pending selection models");
    }

    private static void PartialRecovery()
    {
        JsonElement[] pending = [Transaction("bad", "故障"), Transaction("good", "已完成"), Transaction("later", "继续执行")];
        var fake = new Fake { Pending = pending };
        fake.Action = (operation, id) => {
            Check(operation == "resume", "authorized transaction must use resume");
            if (id == "bad") throw new IOException("isolated failure");
            fake.Pending = fake.Pending.Where(row => FilmDeletionWindow.Value(row, "id") != id).ToArray();
            return Fake.Ok(new { phase = "COMPLETED" });
        };
        using var window = new FilmDeletionWindow(fake, confirmBatch: (_, _) => throw new Exception("Repeat authorization"));
        var grid = Field<DataGridView>(window, "pending");
        var tabs = Field<TabControl>(window, "tabs");
        tabs.SelectedIndex = 2;
        Invoke(window, "LoadRows");
        Field<TextBox>(window, "filter").Text = "retry";
        Click(window, "全选筛选结果");
        fake.Calls.Clear();
        Invoke(window, "ResumeSelected");
        Check(fake.Calls.SequenceEqual(new[] {("resume", "bad"), ("resume", "good"), ("resume", "later"), ("list", "")}),
            "one failure does not block the other transactions and there is only one final refresh");
        var progress = Field<ListBox>(window, "progressRows").Items.Cast<string>().ToArray();
        Check(progress.Length == 3 && progress[0].Contains("isolated failure") && progress[2].Contains("COMPLETED"),
            "each result is displayed with its failure or completion reason");
        Check(grid.Rows.Count == 1 && Equals(grid.Rows[0].Cells[0].Value, true) &&
            tabs.SelectedIndex == 2 && Field<TextBox>(window, "filter").Text == "retry",
            "failed checked transaction, tab and filter remain after recovery");
    }

    private static void DeleteConfirmation(string folder)
    {
        JsonElement[] films = [Film("one", "First"), Film("two", "Second")];
        var fake = new Fake { Films = films };
        bool accept = false;
        int confirmations = 0;
        fake.Action = (command, id) => {
            Check((command, id) is ("batch-delete", "one,two") or ("batch-confirm", "batch"), "confirm exact saved batch only");
            return Fake.Ok(BatchUiTest.Result(films));
        };
        using var window = new FilmDeletionWindow(fake, confirmBatch: (batch, physical) => {
            Check(physical, "physical delete mode is stated at confirmation");
            confirmations++;
            BatchUiTest.VerifyDialog(batch, Path.Combine(folder, "poster-size.txt"));
            return accept;
        });
        Invoke(window, "LoadRows");
        Click(window, "全选筛选结果");
        Invoke(window, "Preview", "delete");
        Check(confirmations == 1 && fake.Calls.Count(c => c.Command == "batch-confirm") == 0, "cancel never authorizes");
        accept = true;
        Invoke(window, "Preview", "delete");
        Check(confirmations == 2 && fake.Calls.Count(c => c.Command == "batch-confirm") == 1 &&
            fake.Calls.Last() == ("list", ""), "one confirmation per invocation and one refresh after execution");
    }

    private static void PartialDelete()
    {
        JsonElement[] picked = [Film("bad", "First"), Film("good", "Second")];
        const string retained="影片删除完成；Amane 元数据因缺少安全的并发删除保护，已保留；Amane 图片缓存因缺少单资源删除接口而保留。";
        var untouched = Film("untouched", "Other");
        var fake = new Fake { Films = [.. picked, untouched] };
        fake.Action = (command, key) => {
            if ((command, key) == ("batch-delete", "bad,good")) return Fake.Ok(BatchUiTest.Result(picked));
            Check((command, key) == ("batch-confirm", "batch"), "new deletion confirms the preview batch");
            fake.Films = [picked[0], untouched];
            fake.Pending = [Transaction("bad-checkpoint", "First")];
            return Fake.Ok(new { phase="PARTIAL_FAILURE", error="", transactions=new[]{
                new { plan=picked[0], phase="PARTIAL_FAILURE", error="isolated failure", description="" },
                new { plan=picked[1], phase="COMPLETED", error="", description=retained }
            }});
        };
        using var window = new FilmDeletionWindow(fake, confirmBatch: (_, _) => true);
        Invoke(window, "LoadRows");
        var grid = Field<DataGridView>(window, "films");
        grid.Rows[0].Cells[0].Value = true;
        grid.Rows[1].Cells[0].Value = true;
        fake.Calls.Clear();
        Invoke(window, "Preview", "delete");
        var progress = Field<ListBox>(window, "progressRows").Items.Cast<string>().ToArray();
        Check(progress.Length == 2 && progress[0].Contains("isolated failure") && progress[1].Contains("COMPLETED"),
            "partial new deletion displays both outcomes");
        Check(progress[1].Contains(retained), "completed child keeps all retention details in the operation area");
        Check(fake.Calls.SequenceEqual(new[] {("batch-delete", "bad,good"), ("batch-confirm", "batch"), ("list", "")}),
            "new deletion refreshes once after the batch");
        Check(grid.Rows.Cast<DataGridViewRow>().Select(row => Id(row)).SequenceEqual(new[] {"bad", "untouched"}) &&
            Equals(grid.Rows[0].Cells[0].Value, true) && Equals(grid.Rows[1].Cells[0].Value, false),
            "failed film stays checked, completed film is removed, unrelated film is untouched");
    }

    private static void ResourceDetails()
    {
        const string metadata="Amane 元数据因缺少安全的并发删除保护，已保留";
        const string unknown="Amane 图片缓存状态未核实，无法确认是否存在残留";
        const string unknownCounts="Amane Resource 数据库记录 2 条，磁盘文件 未核实";
        const string fileOnly="Amane Resource 数据库记录 0 条，磁盘文件 1 个";
        const string recordOnly="Amane Resource 数据库记录 1 条，磁盘文件 0 个";
        const string external="Amane 任务 11 已保留，外部后继任务 12";
        var description="影片删除完成；"+metadata+"；"+unknown+"。";
        var single=new { phase="COMPLETED", description, done=new[]{"Amane"},
            amaneDetails=new[]{unknownCounts,external}, steps=new[]{metadata,unknown,unknownCounts,external} };
        var batch=new { phase="COMPLETED", transactions=new[]{
            new { phase="COMPLETED",plan=Film("file","File"),description,
                amaneDetails=new[]{fileOnly,external} },
            new { phase="COMPLETED",plan=Film("record","Record"),description=metadata,
                amaneDetails=new[]{recordOnly} }
        }};
        var fake=new Fake { Pending=[Transaction("resume-id","Pending")] };
        fake.Action=(command,key)=>command switch {
            "confirm" or "status" or "resume" => Fake.Ok(single),
            "batch-confirm" => Fake.Ok(batch),
            _ => throw new Exception("unexpected fixture command "+command)
        };
        using var window=new FilmDeletionWindow(fake);
        var list=Field<ListBox>(window,"progressRows");
        Invoke(window,"Execute","confirm","single");
        Check(list.Items.Cast<string>().Contains(unknownCounts) &&
              list.Items.Cast<string>().Contains(external) &&
              Field<Control>(window,"notice").Text.Contains(unknown),
              "single result shows unknown, Resource counts and successor identities");
        Invoke(window,"Execute","batch-confirm","batch");
        var rows=list.Items.Cast<string>().ToArray();
        Check(rows.Length==2 && rows[0].Contains(fileOnly) && rows[0].Contains(external) &&
              rows[0].Contains(unknown) && rows[1].Contains(recordOnly) && rows[1].Contains(metadata),
              "batch shows both independent counts and all retained or uncertain details");
        Field<TabControl>(window,"tabs").SelectedIndex=2;
        Invoke(window,"LoadRows");
        Field<DataGridView>(window,"pending").Rows[0].Cells[0].Value=true;
        Invoke(window,"ResumeSelected");
        Check(list.Items.Cast<string>().Any(row=>row.Contains(unknown)&&row.Contains(unknownCounts)&&row.Contains(external)),
              "resume displays the same persisted Resource and task detail");
        Check(!window.Visible,"Resource detail fixture must stay hidden");
    }

    private static void RefreshSelection()
    {
        var a = Film("a", "显示");
        var b = Film("b", "隐藏");
        var fake = new Fake { Films = [a, b, Film("processed", "显示旧项")] };
        using var window = new FilmDeletionWindow(fake);
        Invoke(window, "LoadRows");
        var grid = Field<DataGridView>(window, "films");
        foreach (DataGridViewRow row in grid.Rows) row.Cells[0].Value = true;
        var filter = Field<TextBox>(window, "filter");
        filter.Text = "显示";
        fake.Films = [Film("new", "显示新项"), b, a];
        Invoke(window, "LoadRows");
        Check(grid.Rows.Cast<DataGridViewRow>().Select(row => Id(row)).SequenceEqual(new[] {"new", "b", "a"}),
            "new rows follow server order when no column sort was set");
        Check(grid.Rows.Cast<DataGridViewRow>().Where(row => Equals(row.Cells[0].Value, true)).Select(row => Id(row))
            .ToHashSet().SetEquals(new[] {"a", "b"}), "only untouched checks survive refresh by ID");
        Check(!grid.Rows[1].Visible && filter.Text == "显示", "refresh respected the active filter");
        filter.Text = "";
        Check(grid.Rows[1].Visible && Equals(grid.Rows[1].Cells[0].Value, true), "clearing search exposes retained hidden check");
    }

    private static void Posters(string folder)
    {
        string red = Path.Combine(folder, "red.png"), blue = Path.Combine(folder, "blue.png");
        void PosterFile(string path, Color color)
        {
            using var image = new Bitmap(180, 240);
            using (var paint = Graphics.FromImage(image)) paint.Clear(color);
            image.Save(path, System.Drawing.Imaging.ImageFormat.Png);
        }
        PosterFile(red, Color.Red);
        PosterFile(blue, Color.Blue);
        JsonElement[] films = [Film("red", "Local image", red), Film("missing", "Missing image")];
        var fake = new Fake { Films = films, Pending = [Transaction("blue", "Second local image", blue)] };
        using var window = new FilmDeletionWindow(fake);
        Invoke(window, "LoadRows");
        var grid = Field<DataGridView>(window, "films");
        var pending = Field<DataGridView>(window, "pending");
        int Center(DataGridViewRow row) => ((Bitmap)row.Cells[1].Value!).GetPixel(34, 44).ToArgb();
        Check(Center(grid.Rows[0]) == Color.Red.ToArgb() && Center(grid.Rows[1]) == Color.Black.ToArgb() &&
            Center(pending.Rows[0]) == Color.Blue.ToArgb(), "real thumbnails keep each record's local image or black placeholder");
        string fixture = Path.Combine(folder, "films.json");
        File.WriteAllText(fixture, JsonSerializer.Serialize(films));
        FilmIdentityUiTest.Verify(fixture);
    }

    private static void IssuesOnly()
    {
        var fake = new Fake { Issues = [JsonSerializer.SerializeToElement(new { key="extra", name="附件", reason="非正片" })] };
        using var window = new FilmDeletionWindow(fake);
        Invoke(window, "LoadRows");
        Field<TabControl>(window, "tabs").SelectedIndex = 1;
        var grid = Field<DataGridView>(window, "issues");
        Check(!grid.MultiSelect && grid.Columns.Cast<DataGridViewColumn>().All(c => c is not DataGridViewCheckBoxColumn),
            "anomaly list remains single-selection with no batch selection");
        Field<TextBox>(window, "filter").Text = "非正片";
        Check(grid.Rows[0].Visible && Field<DataGridView>(window, "films").Rows.Count == 0, "issue search leaves the movie list empty");
        var attached=grid.Rows[0];
        fake.Issues = [JsonSerializer.SerializeToElement(new {key="extra",name="附件",reason="非正片：确认为附带视频"})];
        Invoke(window, "LoadRows");
        Check(ReferenceEquals(attached,grid.Rows[0]), "changed diagnostic text keeps the same issue identity");
        Invoke(window, "Preview", "delete");
        Invoke(window, "ResumeSelected");
        Check(fake.Calls.SequenceEqual(new[] {("list", ""),("list", "")}), "anomaly tab cannot submit a delete or resume command");
    }

    private static void RecoveryRefreshFailure()
    {
        var fake = new Fake { Pending = [Transaction("one","One")] };
        fake.Action = (command, key) => {
            Check((command, key)==("resume","one"), "only the selected transaction was resumed");
            fake.ListFailure="isolated refresh failure";
            return Fake.Ok(new { phase = "COMPLETED" });
        };
        using var window = new FilmDeletionWindow(fake);
        Field<TabControl>(window, "tabs").SelectedIndex = 2;
        Invoke(window, "LoadRows");
        Field<DataGridView>(window, "pending").Rows[0].Cells[0].Value = true;
        Invoke(window, "ResumeSelected");
        var notice=Field<Control>(window,"notice").Text;
        Check(notice.Contains("完成 1") && notice.Contains("isolated refresh failure"),
            "completed transaction and failure to refresh are both reported");
        Check(fake.Calls.SequenceEqual(new[] {("list",""),("resume","one"),("list","")}), "failed refresh does not repeat the operation");
    }

    private static void ProcessingScope()
    {
        string first = new string('a', 40) + "-1", second = new string('b', 40) + "-2", hidden = new string('c', 40) + "-3";
        JsonElement Row(string key, string name) => JsonSerializer.SerializeToElement(new { key, name, source = "fixture", reason = "" });
        var fake = new Fake { Review = [Row(first,"匹配一"), Row(second,"匹配二"), Row(hidden,"其他")] };
        fake.Action = (command, key) => {
            Check(command == "classify-file", "review batch uses classification only");
            if (key == first) throw new IOException("isolated class failure");
            return Fake.Ok(new { message = "ok" });
        };
        int confirmations = 0;
        using var window = new ProcessingWindow(fake, _ => throw new Exception("No external open"), text => {
            confirmations++;
            Check(text.Contains("匹配一") && text.Contains("匹配二") && !text.Contains("其他"), "one confirmation states exact visible scope");
            return true;
        });
        var tabs = Field<TabControl>(window, "tabs");
        tabs.SelectedIndex = 2;
        Invoke(window, "Read", false);
        Field<TextBox>(window, "filter").Text = "匹配";
        Click(window, "全选筛选结果");
        fake.Calls.Clear();
        Invoke(window, "Apply", "main");
        Check(confirmations == 1 && fake.Calls.SequenceEqual(new[] {("classify-file", first), ("classify-file", second), ("processing-tasks", "")}),
            "one confirmation, independent failures, one refresh, hidden row excluded");
        var feedback = Field<Label>(window, "feedback");
        Check(feedback.Text.Contains("失败 1") && feedback.AccessibleDescription!.Contains("isolated class failure"), "per-item reason remains readable");
    }

    private static void ProcessingAnchor()
    {
        var fake = new Fake { Processing = Enumerable.Range(0, 60)
            .Select(i => Film(i.ToString(), $"Film {i:000}")).ToArray() };
        using var window = new ProcessingWindow(fake, _ => throw new InvalidOperationException("No external open"));
        var grid = Field<DataGridView[]>(window, "grids")[0];
        PrepareScroll(grid);
        Invoke(window, "Read", false);
        grid.Sort(grid.Columns["name"]!, System.ComponentModel.ListSortDirection.Descending);
        grid.CurrentCell = grid.Rows[28].Cells[1];
        grid.FirstDisplayedScrollingRowIndex = 23;
        string anchor = Top(grid);
        var selected = new[] { Id(grid.Rows[28]), Id(grid.Rows[30]) };
        grid.Rows[30].Selected = true;
        fake.Processing = fake.Processing.Where(row => FilmDeletionWindow.Value(row, "key") != "58").ToArray();
        Invoke(window, "Read", false);
        Check(Top(grid) == anchor, "processing refresh must retain the visible stable ID after a row above it is removed");
        Check(grid.SortOrder == SortOrder.Descending, "processing sort retained");
        Check(grid.SelectedRows.Cast<DataGridViewRow>().Select(row => Id(row)).ToHashSet().SetEquals(selected),
            "processing selected IDs retained");
    }

    [STAThread]
    private static int Main(string[] args)
    {
        // Synchronous Mock replies, no WinForms message loop and no top-level window is shown.
        WindowsFormsSynchronizationContext.AutoInstall = false;
        try {
            switch (args[0]) {
                case "layout": LayoutBounds(false); break;
                case "layout_stress": LayoutBounds(true); break;
                case "films": FilmSelection(); break;
                case "filtered": FilteredSelection(); break;
                case "pending_checks": PendingSelection(false); break;
                case "pending_native": PendingSelection(true); break;
                case "resume_partial": PartialRecovery(); break;
                case "resume_refresh_failure": RecoveryRefreshFailure(); break;
                case "delete_confirm": DeleteConfirmation(args[1]); break;
                case "delete_partial": PartialDelete(); break;
                case "resource_details": ResourceDetails(); break;
                case "delete_one_scroll": BatchUiTest.Scroll(false); break;
                case "delete_consecutive_scroll": BatchUiTest.Scroll(true); break;
                case "refresh_checks": RefreshSelection(); break;
                case "posters": Posters(args[1]); break;
                case "issues": IssuesOnly(); break;
                case "processing": ProcessingAnchor(); break;
                case "processing_scope": ProcessingScope(); break;
                default: throw new ArgumentException("Invalid scenario " + args[0]);
            }
            Console.WriteLine("PASS " + args[0]);
            return 0;
        } catch (Exception error) {
            Console.Error.WriteLine(error);
            return 1;
        }
    }
}








