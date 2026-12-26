// Session and CSRF are issued by Flask. No cookies or tokens are persisted by JS.
export async function api(path, data, signal) {
    const headers = { 'X-CSRF-Token': document.querySelector('meta[name="csrf-token"]').content };
    const options = { headers, credentials: 'same-origin', mode: 'same-origin', signal };
    if (data !== undefined) {
        options.method = 'POST';
        if (data instanceof FormData) options.body = data;
        else {
            headers['Content-Type'] = 'application/json';
            options.body = JSON.stringify(data);
        }
    }
    let response, result;
    try {
        response = await fetch('/api/' + path, options);
        result = await response.json();
    } catch (error) {
        if (error.name === 'AbortError') throw error;
        if (!response) throw new Error('无法连接本地服务，请检查服务是否运行。');
        if (response.ok) throw new Error('服务返回的数据格式异常。');
    }
    if (!response.ok || !result?.success) {
        const expired = [401, 403].includes(response.status);
        if (result?.code === 'login_expired') document.dispatchEvent(new Event('session-change'));
        throw new Error(result?.error || (expired ? '会话失效，请刷新页面' : `请求失败（HTTP ${response.status}）`));
    }
    return result.data;
}

export function query(path, params, signal) {
    return api(path + '?' + new URLSearchParams(params), undefined, signal);
}

// Invalidate an old response even when a fetch implementation ignores AbortSignal.
export function latestRequest() {
    let active;
    function cancel() {
        active?.abort();
        active = undefined;
    }
    async function run(load, apply, onError) {
        cancel();
        const current = new AbortController();
        active = current;
        try {
            const data = await load(current.signal);
            if (current === active) apply(data);
        } catch (error) {
            if (current !== active) return;
            if (onError) onError(error);
            else throw error;
        } finally {
            if (current === active) active = undefined;
        }
    }
    return { run, cancel };
}
