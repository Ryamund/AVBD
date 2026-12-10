using System.Text.Json;
using Avbd;

internal static class FilmIdentityUiTest
{
    static void Check(bool ok,string reason){if(!ok)throw new InvalidOperationException(reason);}
    [STAThread]
    static void Main(string[] args)=>Verify(args[0]);

    internal static void Verify(string path)
    {
        using var data=JsonDocument.Parse(File.ReadAllText(path));
        var pref=Path.Combine(Path.GetDirectoryName(path)!,"size.txt");
        int posters=0,missing=0;
        foreach(var film in data.RootElement.EnumerateArray()){
            using var form=new FilmConfirmation(film,true,pref);
            form.PerformLayout();
            Check(!form.Visible && form.AcceptButton==form.CancelButton,"hidden and cancel default");
            Check(form.ConfirmButton.Enabled==(film.GetProperty("issues").GetArrayLength()==0),"asset ownership gate");
            foreach(var field in FilmConfirmation.Fields)
                Check(form.Identity.Text.Contains(field.Label+"　"+film.GetProperty("identity").GetProperty(field.Key).GetString()),field.Key);
            foreach(int px in new[]{100,220,320}){
                form.Pixels.Value=px;form.PerformLayout();
                Check(Math.Abs(form.Picture.Width-px)<=8,$"poster width {form.Picture.Width}, expected {px}");
                Check(form.Picture.Right<=form.Identity.Left && form.Identity.Width>260 && form.Identity.Height>=220,"identity layout");
            }
            using var again=new FilmConfirmation(film,true,pref);
            Check(again.Pixels.Value==320,"saved preference");
            if(form.Picture.Image!=null){
                using var original=Image.FromFile(film.GetProperty("poster").GetString()!);
                Check(original.Size==form.Picture.Image.Size,"original resolution");
                using var viewer=FilmConfirmation.LargePoster((Bitmap)form.Picture.Image);
                var canvas=viewer.Controls.OfType<Panel>().Single();
                var zoom=viewer.Controls.OfType<CheckBox>().Single();
                zoom.Checked=true;
                Check(canvas.Controls[0].Size==original.Size && viewer.CancelButton!=null && !viewer.Visible,"native zoom/close");
                posters++;
            } else {
                Check(form.Picture.BackColor==Color.Black && string.IsNullOrEmpty(film.GetProperty("poster").GetString()),"black placeholder or image decode failure");
                missing++;
            }
        }
        Check(posters>0 && missing>0,"poster coverage");
        Console.WriteLine($"PASS {posters} original images, {missing} black placeholders, 100/220/320 px, save/reopen, 1:1 viewer and identity fields");
    }
}
