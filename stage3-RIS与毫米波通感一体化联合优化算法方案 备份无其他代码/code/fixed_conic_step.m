function x = fixed_conic_step(A,b,C,h,groups,equality,x,bits)
% 保留已有档位的保护位规则，32 位版本的内部状态也使用 32 位。
work_bits = min(max(24,bits),bits+6);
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
if work_bits > 24
    product = @(matrix,vector) fixed_matmul(matrix,vector,work_bits);
else
    product = @(matrix,vector) matrix*vector;
end
for iteration = 1:96
    % K 和迭代状态均为二进制定点数，矩阵点积使用加宽累加。
    dual = dual+eta*(product(K,extrapolated)+h);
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
    next = fixed_quantize(x-eta*(product(K.',dual)+cost),work_bits);
    extrapolated = 2*next-x;
    x = next;
end
x(end) = x(end)*scale;
end
