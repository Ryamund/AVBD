using System.Text.Json;
using Avbd;
using static RecoverySelectionTest;

internal static class BatchUiTest
{
    internal static object Result(IEnumerable<JsonElement> plans, params string[] failed) => new {
        id = "batch", phase = failed.Length == 0 ? "COMPLETED" : "PARTIAL_FAILURE", error = "",
        transactions = plans.Select(plan => {
            bool failure = failed.Contains(FilmDeletionWindow.Value(plan, "key"));
            return new { plan, phase = failure ? "PARTIAL_FAILURE" : "COMPLETED", error = failure ? "isolated failure" : "" };
        }).ToArray()
    };

    internal static void Scroll(bool consecutive)
    {
        var data = Enumerable.Range(0, 70).Select(i =>
            Film(i.ToString(), $"Film {i:000} {(i % 2 == 0 ? "匹配" : "其他")}")).ToArray();
        var fake = new Fake { Films = data };
        string[] submitted = [];
        fake.Action = (command, key) => {
            if (command == "batch-delete") {
                submitted = key.Split(',');
                return Fake.Ok(Result(data.Where(row => submitted.Contains(FilmDeletionWindow.Value(row, "key")))));
            }
            Check(command == "batch-confirm" && key == "batch", "only the saved batch is confirmed");
            fake.Films = fake.Films.Where(row => !submitted.Contains(FilmDeletionWindow.Value(row, "key"))).ToArray();
            return Fake.Ok(Result(data.Where(row => submitted.Contains(FilmDeletionWindow.Value(row, "key")))));
        };
        using var window = new FilmDeletionWindow(fake, confirmBatch: (_, _) => true);
        var grid = Field<DataGridView>(window, "films");
        PrepareScroll(grid);
        Invoke(window, "LoadRows");
        Field<TextBox>(window, "filter").Text = "匹配";
        grid.Sort(grid.Columns[2], System.ComponentModel.ListSortDirection.Descending);
        DataGridViewRow Row(string key) => grid.Rows.Cast<DataGridViewRow>().Single(row => Id(row) == key);
        grid.CurrentCell = Row("30").Cells[2];
        grid.FirstDisplayedScrollingRowIndex = Row("32").Index;
        grid.HorizontalScrollingOffset = 53;
        int horizontal = grid.HorizontalScrollingOffset;
        var survivingRow = Row("28");
        Check(horizontal > 0 && Top(grid) == "32", "real hidden grid has a middle anchor and horizontal scroll");

        Row("30").Cells[0].Value = true;
        if (consecutive) Row("32").Cells[0].Value = true;
        Invoke(window, "Preview", "delete");
        Check(Top(grid) == (consecutive ? "28" : "32"), "after the delete keep the same anchor or its next visible ID");
        Check(Id(grid.CurrentRow!) == "28" && ReferenceEquals(survivingRow, grid.CurrentRow), "focus falls to the next visible row without rebuilding it");
        Check(grid.HorizontalScrollingOffset == horizontal && grid.SortOrder == SortOrder.Descending, "horizontal position and sort survive");
        Check(Field<TextBox>(window, "filter").Text == "匹配" && !window.Visible, "filter and hidden mode survive");

        if (consecutive) {
            Row("28").Cells[0].Value = true;
            Invoke(window, "Preview", "delete");
            Check(Top(grid) == "26" && Id(grid.CurrentRow!) == "26", "the next deletion continues from the new visible anchor");
        }
    }

    internal static void VerifyDialog(JsonElement batch, string preferencePath)
    {
        using var confirmation = new FilmBatchConfirmation(batch, true, preferencePath);
        confirmation.PerformLayout();
        var plans = batch.GetProperty("transactions").EnumerateArray().Select(row => row.GetProperty("plan")).ToArray();
        var tabs = confirmation.Controls.OfType<TabControl>().Single();
        Check(tabs.TabPages.Count == plans.Length + 1, "each selected film and the shared task overview are listed");
        Check(confirmation.AcceptButton == confirmation.CancelButton && !confirmation.Visible, "new deletion defaults to cancel");
        for (int i = 0; i < plans.Length; i++) {
            var child = tabs.TabPages[i].Controls.OfType<FilmConfirmation>().Single();
            Check(!child.Visible && child.Identity.Text.Contains(FilmConfirmation.Field(plans[i], "number")),
                "embedded preview stays hidden and shows the correct identity");
        }
    }
}
