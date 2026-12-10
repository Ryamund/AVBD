using System.Text.Json;

namespace Avbd;

internal static class TaskCancellationClient
{
    private static string Field(JsonElement row,string name) => row.TryGetProperty(name,out var value)?value.ToString():"";
    internal static string Identity(string key,string generation) => key+"/"+generation;
    internal static JsonElement[] SelectTargets(IEnumerable<JsonElement> rows) => rows.Where(row=>
        System.Text.RegularExpressions.Regex.IsMatch(Field(row,"key"),"^(?:[a-f0-9]{40,64}-[0-9]+|download-[a-f0-9]{32})$"))
        .DistinctBy(row=>Identity(Field(row,"key"),Generation(row))).ToArray();
    internal static string Generation(JsonElement row)
    {
        var value=Field(row,"taskGeneration");
        if(System.Text.RegularExpressions.Regex.IsMatch(value,"^[a-zA-Z0-9-]{1,64}$"))return value;
        return Field(row,"generationOrigin")=="legacy-schema-v1" ? "legacy-1" : "";
    }
    internal static string DisplayStatus(string status,string external="") => (status,external) switch
    {
        ("STOPPING","SUBMITTED")=>"正在停止 AVBD 后续处理，外部工作可能继续",
        ("CANCELLED",_)=>"已取消",("STOPPING",_)=>"正在安全停止",("UNKNOWN",_)=>"结果待核实",
        ("ALREADY_COMPLETED",_)=>"任务已完成，无需取消",("NOT_SUBMITTED",_)=>"尚未提交外部处理",
        ("UNCONFIRMED",_)=>"取消请求未确认",
        ("SUBMITTED",_)=>"已提交外部处理",_=>"结果待核实"
    };
    internal static string Summary(IEnumerable<string> states) => string.Join("，",states.GroupBy(x=>x)
        .Select(group=>DisplayStatus(group.Key)+" "+group.Count()+" 项"));
    internal static (string Stage,string Reason) Present(IEnumerable<JsonElement> results)
    {
        var members=results.OrderBy(x=>Identity(Field(x,"key"),Field(x,"generation")),StringComparer.Ordinal).ToArray();
        string stage=members.Length==1?DisplayStatus(Field(members[0],"status"),Field(members[0],"external")):
            Summary(members.Select(x=>Field(x,"status")));
        string reason=string.Join(Environment.NewLine,members.Select(x=>Field(x,"message")));
        return (stage,reason);
    }
    private static bool Expected(Exception error) => error is TimeoutException or OperationCanceledException
        or IOException or InvalidOperationException or System.ComponentModel.Win32Exception;
    internal static Reply Validate(Reply reply,string key,string generation)
    {
        if(!reply.Success)return reply;
        try
        {
            using var parsed=JsonDocument.Parse(reply.Message);var data=parsed.RootElement;
            bool identity=Field(data,"key")==key && Field(data,"generation")==generation;
            bool persisted=data.TryGetProperty("requestPersisted",out var flag) && flag.ValueKind==JsonValueKind.True;
            bool stamp=System.Text.RegularExpressions.Regex.IsMatch(Field(data,"requestedUtc"),"^\\d{4}-\\d{2}-\\d{2}T") &&
                DateTimeOffset.TryParse(Field(data,"requestedUtc"),System.Globalization.CultureInfo.InvariantCulture,System.Globalization.DateTimeStyles.None,out _);
            string status=Field(data,"status");
            bool completed=data.TryGetProperty("completionVerified",out var completion) && completion.ValueKind==JsonValueKind.True;
            if(identity && ((status=="ALREADY_COMPLETED" && !persisted && completed) ||
                (persisted && stamp && status is "CANCELLED" or "STOPPING" or "UNKNOWN")))return reply;
        }
        catch(JsonException){}
        return new Reply(false,"取消请求未得到确认，该任务可能仍在处理。",reply.Log);
    }
    internal static async Task<Reply> Query(IControl control,string key,string generation,CancellationToken token=default)
    {
        try {return Validate(await control.Run("avbd-task-cancellation","-TaskKey",key,"-TaskGeneration",generation).WaitAsync(TimeSpan.FromSeconds(8),token),key,generation);}
        catch(Exception error) when(Expected(error)){return new Reply(false,"结果待核实："+error.Message,"");}
    }
    internal static async Task<Reply> CancelAndReconcile(IControl control,string key,string generation,string commandId,CancellationToken token=default)
    {
        var reply=await Cancel(control,key,generation,commandId,token);
        if(reply.Success || generation.Length==0 || token.IsCancellationRequested)return reply;
        var query=await Query(control,key,generation,token);
        return query.Success?query with {Log=query.Log+Environment.NewLine+reply.Message}:
            new Reply(false,reply.Message+"；"+query.Message,reply.Log);
    }
    internal static async Task<Reply> Cancel(IControl control, string key, string generation, string commandId,CancellationToken token=default)
    {
        if (!System.Text.RegularExpressions.Regex.IsMatch(key, "^(?:[a-f0-9]{40,64}-[0-9]+|download-[a-f0-9]{32})$"))
            return new Reply(false, "请选择已登记的 AVBD 处理任务。", "");
        if(!System.Text.RegularExpressions.Regex.IsMatch(generation,"^[a-zA-Z0-9-]{1,64}$"))
            return new Reply(false,"任务缺少有效代次，已拒绝取消。","");
        try
        {
            return Validate(await control.Run("cancel-avbd-task", "-TaskKey", key,
                "-TaskGeneration", generation,
                "-CommandId", commandId).WaitAsync(TimeSpan.FromSeconds(8),token),key,generation);
        }
        catch (Exception error) when (Expected(error))
        {
            return new Reply(false, "取消结果待核实："+error.Message, "");
        }
    }
}
