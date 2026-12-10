using System.Text.Json;
using System.Text.Json.Nodes;

namespace Avbd;

// Window-local projection only. Durable cancellation authority remains in the Runtime.
internal sealed class CancellationRefreshState : IDisposable
{
    private sealed class Probe { internal int Attempts; internal int QuietCycles; }
    private readonly Dictionary<string,Probe> pending=new();
    private readonly Dictionary<string,JsonElement> results=new();
    private readonly CancellationTokenSource lifetime=new();
    private bool polling;
    private bool cycling;
    internal bool Cancelling { get; private set; }
    internal bool Closed { get; private set; }
    internal long Revision { get; private set; }
    internal int PendingCount=>pending.Count;
    internal CancellationToken Token=>lifetime.Token;
    private static string Field(JsonElement row,string name)=>row.TryGetProperty(name,out var value)?value.ToString():"";
    internal static IEnumerable<JsonElement> Members(JsonElement row)=>row.TryGetProperty("members",out var members) && members.ValueKind==JsonValueKind.Array?members.EnumerateArray():new[]{row};
    internal void BeginCancellation(){Cancelling=true;Revision++;}
    internal void EndCancellation(){Cancelling=false;}
    internal bool CanApplyNormal(long revision)=>!Closed && !Cancelling && Revision==revision;
    internal async Task NormalCycleAsync(Func<Task> normal,Func<Task> local)
    {
        if(Closed || Cancelling || cycling)return;
        cycling=true;
        try
        {
            await normal();
            if(!Closed && !Cancelling)await local();
        }
        finally{cycling=false;}
    }
    private static bool Terminal(JsonElement data)=>Field(data,"status") is "CANCELLED" or "ALREADY_COMPLETED" or "UNKNOWN";
    private bool ConfirmedStopping(string identity)=>results.TryGetValue(identity,out var data) && Field(data,"status")=="STOPPING" &&
        data.TryGetProperty("requestPersisted",out var intent) && intent.ValueKind==JsonValueKind.True;
    internal void Accept(string key,string generation,Reply reply)
    {
        if(Closed || generation.Length==0)return;
        string identity=TaskCancellationClient.Identity(key,generation);
        var validated=TaskCancellationClient.Validate(reply,key,generation);
        if(validated.Success)
        {
            using var parsed=JsonDocument.Parse(validated.Message);var data=parsed.RootElement.Clone();
            if(results.TryGetValue(identity,out var old) && Field(old,"status")=="CANCELLED" && Field(data,"status")=="STOPPING")return;
            results[identity]=data;
            if(Terminal(data))pending.Remove(identity);
            else if(!pending.ContainsKey(identity))pending[identity]=new Probe();
        }
        else
        {
            if(!results.TryGetValue(identity,out var previous) || !TaskCancellationClient.Validate(new Reply(true,previous.GetRawText(),""),key,generation).Success)
                results[identity]=JsonSerializer.SerializeToElement(new {key,generation,requestPersisted=false,status="UNCONFIRMED",message=validated.Message});
            if(!pending.ContainsKey(identity) && (!results.TryGetValue(identity,out var known) || !Terminal(known)))pending[identity]=new Probe();
        }
    }
    internal async Task PollAsync(IControl control)
    {
        if(Closed || Cancelling || polling)return;
        polling=true;
        try
        {
            foreach(var (identity,probe) in pending.ToArray())
            {
                if(Closed || Cancelling)break;
                if(probe.Attempts>=6)
                {
                    // Confirmed intent still needs a final authoritative result. Use every third
                    // existing normal cycle, rather than losing the observation or polling faster.
                    if(probe.QuietCycles<2){probe.QuietCycles++;continue;}
                    probe.QuietCycles=0;
                }
                int slash=identity.LastIndexOf('/');string key=identity[..slash],generation=identity[(slash+1)..];
                if(probe.Attempts<6)probe.Attempts++;
                var reply=await TaskCancellationClient.Query(control,key,generation,Token);
                if(Closed)break;
                if(!pending.TryGetValue(identity,out var current) || !ReferenceEquals(current,probe))continue;
                Accept(key,generation,reply);
                if(probe.Attempts>=6 && !ConfirmedStopping(identity))pending.Remove(identity);
            }
        }
        finally{polling=false;}
    }
    internal void ObserveNormal(IEnumerable<JsonElement> rows)
    {
        var members=rows.SelectMany(Members).ToArray();
        foreach(var identity in pending.Keys.ToArray())
        {
            int slash=identity.LastIndexOf('/');string key=identity[..slash],generation=identity[(slash+1)..];
            var sameKey=members.Where(m=>Field(m,"key")==key && TaskCancellationClient.Generation(m).Length>0).ToArray();
            if(sameKey.Length>0 && !sameKey.Any(m=>TaskCancellationClient.Generation(m)==generation))pending.Remove(identity);
        }
    }
    internal JsonElement Merge(JsonElement row)
    {
        var members=TaskCancellationClient.SelectTargets(Members(row));
        var local=members.Select(m=>TaskCancellationClient.Identity(Field(m,"key"),TaskCancellationClient.Generation(m)))
            .Where(results.ContainsKey).Select(key=>results[key]).ToArray();
        if(local.Length==0)return row.Clone();
        var fields=JsonNode.Parse(row.GetRawText())!.AsObject();
        string stage=fields["avbdBaseStage"]?.ToString()??Field(row,"stage");
        string reason=fields["avbdBaseReason"]?.ToString()??Field(row,"reason");
        fields["avbdBaseStage"]=stage;fields["avbdBaseReason"]=reason;
        var facts=local.Where(data=>Field(data,"status")!="UNCONFIRMED").ToArray();
        if(facts.Length>0)
        {
            var presentation=TaskCancellationClient.Present(facts);
            fields["stage"]=facts.Length==members.Length?presentation.Stage:stage+"；"+$"{facts.Length}/{members.Length} 个成员："+presentation.Stage;
            if(facts.Length==members.Length && facts.All(d=>Field(d,"status")!="ALREADY_COMPLETED"))
            {fields["retryKey"]="";fields["processing"]=false;fields["active"]=false;fields["failed"]=false;}
        }
        fields["reason"]=string.Join(Environment.NewLine,new[]{reason}.Concat(local.Select(d=>Field(d,"message"))).Where(s=>s.Length>0).Distinct());
        var map=new JsonObject();foreach(var data in local)map[TaskCancellationClient.Identity(Field(data,"key"),Field(data,"generation"))]=JsonNode.Parse(data.GetRawText());
        fields["avbdCancellation"]=map;
        return JsonSerializer.SerializeToElement(fields);
    }
    public void Dispose(){if(Closed)return;Closed=true;pending.Clear();lifetime.Cancel();lifetime.Dispose();}
}
