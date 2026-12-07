function x = fixed_conic_step(A,b,C,h,groups,equality,x,bits)
% PDHG 求解同一个 SCA 锥子问题。内部状态留 6 个保护位。
work_bits = min(24,bits+6);
if bits == 0, work_bits = 0; end
scale = max(norm(A,'fro'),eps);
A = A/scale;
b = b/scale;
% x(end) 使用归一化目标值，故 t 的系数保持原值。
A(:,end) = A(:,end)*scale;
x(end) = x(end)/scale;
K = [C; equality; A];
h = [h; zeros(size(equality,1),1); -b];
K = fixed_quantize(K,work_bits);
h = fixed_quantize(h,work_bits);
eta = .95/max(norm(K,2),1);
cost = zeros(size(x));
cost(end) = -1;
dual = zeros(size(h));
extrapolated = x;
inequality = numel(h)-numel(b)+1:numel(h);
for iteration = 1:96
    % K 和迭代状态均为二进制定点数，矩阵点积使用加宽累加。
    dual = dual+eta*(K*extrapolated+h);
    for g = 1:numel(groups)
        ix = groups{g};
        t = dual(ix(1));
        w = dual(ix(2:end));
        magnitude = norm(w);
        if magnitude <= t
            dual(ix) = 0;
        elseif magnitude > -t
            mid = (t+magnitude)/2;
            dual(ix) = [t-mid; w*(1-mid/magnitude)];
        end
    end
    dual(inequality) = max(dual(inequality),0);
    dual = fixed_quantize(dual,work_bits);
    next = fixed_quantize(x-eta*(K.'*dual+cost),work_bits);
    extrapolated = 2*next-x;
    x = next;
end
x(end) = x(end)*scale;
end
