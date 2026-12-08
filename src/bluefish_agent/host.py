"""MaiBot message capability compatibility without changing third-party Host code."""
async def recent_messages(ctx,scope,limit=12,hours=1):
    if hasattr(ctx,'call_capability'):
        result=await ctx.call_capability('message.get_recent',chat_id=scope,limit=limit,hours=hours)
    else:
        # SDK 2.16's convenience method accepts chat_id and limit, not hours.
        result=await ctx.message.get_recent(scope,limit=limit)
    if isinstance(result,dict):
        if result.get('success') is False:raise RuntimeError('Host recent-message lookup failed')
        result=result.get('messages')
    if not isinstance(result,list):raise RuntimeError('Unexpected Host recent-message shape')
    from .channel import original_message
    return [original_message(message) for message in result if isinstance(message,dict)]
